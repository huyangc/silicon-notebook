from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryFile
from threading import Event

from app.domain.cancellation import CoreCancellation

_REQUIRED_SCRIPTS = ("project_manager.py", "svg_quality_checker.py", "svg_to_pptx.py")
_ENV_KEYS = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR")
_POLL_INTERVAL = 0.1
_TERMINATE_GRACE_SECONDS = 2
_NATIVE_EXPORT_BLOCK = "(blocks --native-charts-and-tables export)"
_logger = logging.getLogger(__name__)


class PresentationCancelled(CoreCancellation):
    pass


class PptMasterToolError(Exception):
    pass


@dataclass(frozen=True)
class SvgQualityCheckResult:
    passed: bool
    blocking_errors_by_file: dict[str, list[str]]
    summary: str


class PptMasterAdapter:
    def __init__(self, skill_dir: Path | None, python_bin: str, timeout_seconds: float):
        self.skill_dir = skill_dir
        self._python = python_bin or sys.executable
        self._timeout = timeout_seconds

    def availability(self) -> tuple[bool, str]:
        if self.skill_dir is None:
            return False, "ppt_master_not_configured"
        if not all((self.skill_dir / "scripts" / name).is_file() for name in _REQUIRED_SCRIPTS):
            return False, "ppt_master_scripts_missing"
        return True, ""

    def _run_script(
        self, script_rel_path: str, args: list[str], *, cwd: Path,
        cancel_event: Event | None, report_on_failure: bool = False,
    ) -> tuple[int, str]:
        if cancel_event is not None and cancel_event.is_set():
            raise PresentationCancelled
        if self.skill_dir is None:
            raise PptMasterToolError("ppt_master_not_configured")
        script = (self.skill_dir / script_rel_path).resolve()
        if not script.is_file() or not script.is_relative_to(self.skill_dir.resolve()):
            raise PptMasterToolError("ppt_master_script_missing")
        env = {key: os.environ[key] for key in _ENV_KEYS if key in os.environ}
        env["PYTHONIOENCODING"] = "utf-8"
        try:
            with TemporaryFile(dir=cwd) as output, subprocess.Popen(
                [self._python, "-B", str(script), *args],
                cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                stdout=output, stderr=subprocess.DEVNULL,
            ) as proc:
                deadline = time.monotonic() + self._timeout
                while proc.poll() is None:
                    cancelled = cancel_event is not None and cancel_event.is_set()
                    remaining = deadline - time.monotonic()
                    if cancelled or remaining <= 0:
                        proc.terminate()
                        try:
                            proc.wait(timeout=_TERMINATE_GRACE_SECONDS)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait()
                        if cancelled:
                            raise PresentationCancelled
                        raise PptMasterToolError("ppt_master_timeout")
                    time.sleep(min(_POLL_INTERVAL, remaining))
                if cancel_event is not None and cancel_event.is_set():
                    raise PresentationCancelled
                if proc.returncode != 0 and not (report_on_failure and proc.returncode == 1):
                    raise PptMasterToolError("ppt_master_command_failed")
                output.seek(0)
                return proc.returncode, output.read().decode("utf-8", errors="replace")
        except OSError:
            raise PptMasterToolError("ppt_master_command_failed") from None

    def init_workspace(
        self, workspace_dir: Path, project_name: str, canvas_format: str, *,
        cancel_event: Event | None = None,
    ) -> Path:
        workspace_dir = workspace_dir.resolve()
        workspace_dir.mkdir(parents=True, exist_ok=True)
        self._run_script(
            "scripts/project_manager.py",
            ["init", project_name, "--quick-generate", "--format", canvas_format, "--dir", str(workspace_dir)],
            cwd=workspace_dir, cancel_event=cancel_event,
        )
        projects = [
            path for path in workspace_dir.iterdir()
            if path.is_dir() and not path.is_symlink() and (path / "svg_output").is_dir()
        ]
        if len(projects) != 1:
            raise PptMasterToolError("ppt_master_project_missing")
        project, = projects
        for name in ("svg_output", "images", "notes", "exports", "validation"):
            (project / name).mkdir(exist_ok=True)
        return project

    def calibrate_text(
        self, project_dir: Path, roles: list[str], *, cancel_event: Event | None = None,
    ) -> str:
        args = ["calibrate", str(project_dir)]
        for role in roles:
            args.extend(("--role", role))
        try:
            _, output = self._run_script(
                "scripts/text_measure.py", args, cwd=project_dir, cancel_event=cancel_event,
            )
            return output
        except PptMasterToolError:
            return ""

    def compact_svg_styles(self, project_dir: Path, *, cancel_event: Event | None = None) -> None:
        script = "scripts/compact_svg_styles.py"
        if self.skill_dir is None or not (self.skill_dir / script).is_file():
            return
        try:
            self._run_script(
                script, [str(project_dir / "svg_output"), "--inplace"],
                cwd=project_dir, cancel_event=cancel_event,
            )
        except PptMasterToolError:
            _logger.warning("presentation_svg_compact_fallback")

    def stamp_native_fallbacks(self, project_dir: Path, *, cancel_event: Event | None = None) -> None:
        self._run_script(
            "scripts/stamp_native_fallbacks.py", [str(project_dir / "svg_output"), "--write"],
            cwd=project_dir, cancel_event=cancel_event,
        )

    def check_svg_quality(
        self, project_dir: Path, *, cancel_event: Event | None = None,
        native_charts_and_tables: bool = False,
    ) -> SvgQualityCheckResult:
        report_path = project_dir / "validation" / "svg_quality_report.json"
        report_path.unlink(missing_ok=True)
        code, _ = self._run_script(
            "scripts/svg_quality_checker.py",
            [str(project_dir), "--quick-generate", "--canonical-authoring", "--stage", "final", "--json"],
            cwd=project_dir, cancel_event=cancel_event, report_on_failure=True,
        )
        try:
            report = json.loads(report_path.read_text(encoding="utf-8"))
            if report["schema"] != "ppt-master.svg-quality-report.v1" or report["stage"] != "final":
                raise ValueError
            categories = report["categories"]
            blocking = list(categories["blocking"]["issues"])
            if native_charts_and_tables:
                blocking.extend(
                    issue for issue in categories["introduced"]["issues"]
                    if str(issue["message"]).endswith(_NATIVE_EXPORT_BLOCK)
                )
            errors: dict[str, list[str]] = {}
            for issue in blocking:
                filename = Path(issue.get("file") or "").name
                errors.setdefault(filename, []).append(str(issue["message"]))
            passed = code == 0 and not errors and report["summary"]["errors"] == 0
            return SvgQualityCheckResult(passed, errors, json.dumps(report["summary"]))
        except (KeyError, TypeError, ValueError, OSError):
            raise PptMasterToolError("ppt_master_quality_report_invalid") from None

    def split_notes(self, project_dir: Path, *, cancel_event: Event | None = None) -> None:
        self._run_script(
            "scripts/total_md_split.py", [str(project_dir)],
            cwd=project_dir, cancel_event=cancel_event,
        )

    def finalize_svgs(self, project_dir: Path, *, cancel_event: Event | None = None) -> Path:
        try:
            self._run_script(
                "scripts/finalize_svg.py", [str(project_dir)],
                cwd=project_dir, cancel_event=cancel_event,
            )
            if (project_dir / "svg_final").is_dir():
                return project_dir / "svg_final"
        except PptMasterToolError:
            pass
        _logger.warning("presentation_svg_finalize_fallback")
        return project_dir / "svg_output"

    def export_pptx(
        self, project_dir: Path, *, with_notes: bool, native_charts_and_tables: bool,
        cancel_event: Event | None = None,
    ) -> Path:
        args = [str(project_dir), "--quick-generate", "--with-notes" if with_notes else "--no-notes"]
        if native_charts_and_tables:
            args.append("--native-charts-and-tables")
        self._run_script("scripts/svg_to_pptx.py", args, cwd=project_dir, cancel_event=cancel_event)
        files = [
            path for path in (project_dir / "exports").glob("*.pptx")
            if path.is_file() and not path.is_symlink()
        ]
        if not files:
            raise PptMasterToolError("ppt_master_export_missing")
        return max(files, key=lambda path: (path.stat().st_mtime_ns, path.name))
