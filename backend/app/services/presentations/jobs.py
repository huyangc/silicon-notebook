from __future__ import annotations

import json
import logging
import re
import shutil
import threading
from collections import Counter
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta, timezone
from errno import ENOTEMPTY
from hashlib import file_digest
from inspect import signature
from pathlib import Path
from typing import Any, Literal, NamedTuple
from uuid import uuid4

from app.core.llm_logging import private_model_interaction
from app.models.ask import ASK_QUESTION_MAX_CHARS, AskEvidence
from app.models.presentations import (
    PresentationCatalogResponse,
    PresentationCreateFromAnswerRequest,
    PresentationDetail,
    PresentationFrameworkUpdateRequest,
    PresentationOutline,
    PresentationOutlineUpdateRequest,
    PresentationSlideOutline,
    PresentationSlidePreview,
    PresentationSlideReviseRequest,
    PresentationSourceCitation,
    PresentationSourceMaterials,
    PresentationStyleConfig,
    PresentationSummary,
)
from app.services import background_jobs
from app.services.model_work import ModelPriority, model_work_scope
from app.services.pending_bus import publish_snapshot

from .adapter import PptMasterAdapter, PptMasterToolError, PresentationCancelled
from .catalog import (
    DEFAULT_PRESET_ID,
    DEFAULT_RETRIEVAL_LEVEL,
    MODES,
    PRESETS,
    RETRIEVAL_LEVELS,
    VISUAL_STYLES,
    resolve_style_config,
)
from .engine import (
    OUTLINE_WORKLOAD,
    SVG_WORKLOAD,
    TOOL_TIMEOUT_MESSAGE,
    PptGenerationEngine,
    PresentationGenerationError,
    check_cancelled,
    identify_slides,
    reusable_slide_paths,
    slide_name,
)
from .harness_engine import HarnessPptEngine, harness_sdk_available
from .materials import citation_identity, evidence_citation

MAX_ACTIVE_JOBS_PER_USER = 2
_SLIDE_HISTORY_LIMIT = 3
_ACTIVITY_LOG_LIMIT = 30
_SUPPLEMENT_EVIDENCE_LIMIT = 8
_REVISION_CANCELLED = "已取消本次单页修改，已保留原幻灯片。"
_REVISION_INTERRUPTED = "服务重启导致本次单页修改中断，已保留原幻灯片，请重试。"
_FRAMEWORK_CANCELLED = "已取消本次框架调整，已保留原演示文稿。"
_BELL_MAX_ITEMS = 20
_BELL_TERMINAL_WINDOW = timedelta(hours=24)
_ACTIVE = {"planning", "generating"}
_ID = re.compile(r"[A-Za-z0-9_-]+\Z")
_logger = logging.getLogger(__name__)


class PresentationNotFound(Exception):
    pass


class PresentationConflict(Exception):
    def __init__(self, reason: Literal[
        "outline", "slide_not_ready", "no_slide_history", "revert_failed", "cannot_retry",
    ] = "outline"):
        self.reason = reason


class PresentationBusy(Exception):
    pass


class PresentationUnavailable(Exception):
    pass


class _ActiveJob(NamedTuple):
    user_id: str
    event: threading.Event


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _write(directory: Path, meta: dict) -> None:
    temporary = directory / "meta.tmp"
    temporary.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    temporary.replace(directory / "meta.json")


def _read(directory: Path) -> dict | None:
    try:
        value = json.loads((directory / "meta.json").read_text(encoding="utf-8"))
        if not isinstance(value, dict):
            return None
        if outline := value.get("outline"):
            for number, slide in enumerate(outline["slides"], 1):
                if not slide.get("slide_id"):
                    slide["slide_id"] = f"legacy-p{number}"
        return value
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def _prune_empty_directory(directory: Path) -> None:
    try:
        directory.rmdir()
    except FileNotFoundError:
        pass
    except OSError as exc:
        if exc.errno != ENOTEMPTY:
            raise


def _framework_retrieval_query(slide: PresentationSlideOutline) -> str:
    items = [slide.title]
    remaining = ASK_QUESTION_MAX_CHARS - len(slide.title)
    for item in (*slide.key_points, slide.visual_notes):
        if item and len(item) + 1 <= remaining:
            items.append(item)
            remaining -= len(item) + 1
    return "\n".join(items)


def _initial_slides(outline: PresentationOutline, config: PresentationStyleConfig) -> list[dict]:
    return [PresentationSlidePreview(
        page_number=slide.page_number, title=slide.title, role=slide.role,
        speaker_notes=slide.speaker_notes if config.with_notes else "",
        has_preview=False, revision=0,
    ).model_dump(mode="json") for slide in outline.slides]


def _preview_hash(path: Path) -> str:
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def _copy_note(source: Path, target: Path) -> None:
    if source.is_file():
        shutil.copyfile(source, target)
    else:
        target.unlink(missing_ok=True)


def _supplement_citations(evidence: AskEvidence, notebook_id: str, citations: list[dict]) -> list[dict]:
    def identity(citation: dict) -> tuple:
        source = citation.get("source_id")
        element = citation.get("element_id")
        if source and element:
            return (source, element)
        return (source, citation.get("source_file_name"), citation.get("location_label"), citation.get("quoted_span"))

    seen = {identity(citation) for citation in citations}
    extra = []
    for item in evidence.items:
        citation = evidence_citation(item, notebook_id)
        if citation is None:
            continue
        key = identity(citation)
        if key not in seen:
            seen.add(key)
            extra.append(citation)
            if len(extra) == _SUPPLEMENT_EVIDENCE_LIMIT:
                break
    return extra


def _merge_materials(materials: dict | None, citations: list[dict], new_image_count: int) -> dict | None:
    if not citations and not new_image_count:
        return materials
    materials = materials or PresentationSourceMaterials().model_dump(mode="json")
    merged = list(materials.get("citations", []))
    seen = {citation_identity(citation) for citation in merged}
    for citation in citations:
        key = citation_identity(citation)
        if key not in seen:
            seen.add(key)
            merged.append(citation)
    return {**materials, "citations": merged, "image_count": materials.get("image_count", 0) + new_image_count}


def _activity_entry(meta: dict, stage: str, message: str) -> list[dict]:
    entries = meta.get("activity_log", [])
    if not message or (entries and (stage, message) == (entries[-1]["stage"], entries[-1]["message"])):
        return entries
    return [*entries, {"timestamp": _now(), "stage": stage, "message": message}][-_ACTIVITY_LOG_LIMIT:]


class PresentationJobs:
    def __init__(self, *, settings, storage_dir, models, source_files, ask_state, sources,
                 asset_reader, adapter: PptMasterAdapter | None = None,
                 engine_type: type[PptGenerationEngine] = PptGenerationEngine,
                 evidence_retriever: Callable[..., AskEvidence] | None = None,
                 can_read_notebook: Callable[[str, str], bool] | None = None):
        self._settings = settings
        self._storage_dir = storage_dir
        self._models = models
        self._ask_state = ask_state
        self._evidence_retriever = evidence_retriever
        self._adapter = adapter if adapter is not None else PptMasterAdapter(
            Path(settings.ppt_master_skill_dir) if settings.ppt_master_skill_dir else None,
            settings.ppt_master_python_bin, settings.ppt_master_cli_timeout_seconds,
        )
        self._engine = engine_type(
            settings=settings, models=models, adapter=self._adapter, source_files=source_files,
            sources=sources, asset_reader=asset_reader,
            **({
                "evidence_retriever": evidence_retriever,
                "can_read_notebook": can_read_notebook,
            } if issubclass(engine_type, HarnessPptEngine) else {}),
        )
        self._lock = threading.Lock()
        self._active: Counter[str] = Counter()
        self._cancellations: dict[Path, _ActiveJob] = {}
        self._purging_notebooks: set[str] = set()
        self._closed = False

    def _notebook_options(self, method, directory: Path, initial: dict, event: threading.Event, record_materials,
                          **context) -> dict:
        if "on_citations" not in signature(method).parameters:
            return {}

        def activity(message: str) -> None:
            with self._lock:
                check_cancelled(event)
                meta = _read(directory)
                if meta is None or meta.get("deleted"):
                    raise PresentationCancelled
                log = _activity_entry(meta, meta["stage"], message)
                if log == meta.get("activity_log", []):
                    return
                self._update(directory, meta, activity_log=log)
            publish_snapshot(initial["user_id"])

        return dict(user_id=initial["user_id"], on_citations=record_materials, on_activity=activity, **context)

    def _root(self) -> Path:
        return self._storage_dir().resolve() / "presentations"

    def _directory(self, notebook_id: str, presentation_id: str) -> Path:
        if not _ID.fullmatch(notebook_id) or not _ID.fullmatch(presentation_id):
            raise PresentationNotFound
        root = self._root()
        directory = root / notebook_id / presentation_id
        if directory.resolve() != directory:
            raise PresentationNotFound
        return directory

    def _owned(self, notebook_id: str, presentation_id: str, user_id: str) -> tuple[Path, dict]:
        if notebook_id in self._purging_notebooks:
            raise PresentationNotFound
        directory = self._directory(notebook_id, presentation_id)
        meta = _read(directory) if not (directory / "meta.json").is_symlink() else None
        if (meta is None or meta.get("notebook_id") != notebook_id or meta.get("id") != presentation_id
                or meta.get("user_id") != user_id or meta.get("deleted")):
            raise PresentationNotFound
        return directory, meta

    def recover_on_start(self) -> None:
        changed_users = set()
        with self._lock:
            for path in self._root().glob("*/*/meta.json"):
                directory = path.parent
                if directory.resolve() != directory or path.is_symlink():
                    continue
                meta = _read(directory)
                if meta is None:
                    continue
                if meta.get("deleted"):
                    self._discard_deleted_job(directory)
                elif meta.get("status") in _ACTIVE and directory not in self._cancellations:
                    if build_id := meta.get("framework_change"):
                        shutil.rmtree(directory / "workspace" / "builds" / build_id, ignore_errors=True)
                        self._update(directory, meta, **self._framework_done(
                            meta, "服务重启导致本次框架调整中断，已保留原演示文稿，请重试。",
                        ))
                    elif change := meta.get("slide_change"):
                        workspace = directory / "workspace"
                        shutil.rmtree(workspace / "builds" / change["id"], ignore_errors=True)
                        if change["revise"]:
                            shutil.rmtree(self._history_dir(workspace, change["page"]) / change["id"], ignore_errors=True)
                        self._update(directory, meta, **self._slide_done(meta, _REVISION_INTERRUPTED))
                    else:
                        self._update(directory, meta, status="failed", stage="failed", error_code="interrupted",
                                     user_message="服务重启导致演示文稿生成中断，请重新生成。",
                                     slides=[], preview_paths={}, preview_hashes={})
                    changed_users.add(meta.get("user_id"))
        for user_id in changed_users:
            publish_snapshot(user_id)

    @staticmethod
    def _discard_deleted_job(directory: Path) -> None:
        if directory.exists():
            shutil.rmtree(directory)
        _prune_empty_directory(directory.parent)

    def _is_deleted(self, directory: Path, meta: dict | None) -> bool:
        return directory.parent.name in self._purging_notebooks or bool(meta and meta.get("deleted"))

    def purge_notebook(self, notebook_id: str) -> None:
        changed_users = set()
        try:
            with self._lock:
                parent = self._directory(notebook_id, "_").parent
                self._purging_notebooks.add(notebook_id)
                for directory, job in self._cancellations.items():
                    if directory.parent == parent:
                        job.event.set()
                        changed_users.add(job.user_id)
                if not parent.exists():
                    return
                for directory in parent.iterdir():
                    if directory.is_symlink() or not directory.is_dir():
                        directory.unlink()
                        continue
                    meta = _read(directory) if not (directory / "meta.json").is_symlink() else None
                    if meta and meta.get("user_id"):
                        changed_users.add(meta["user_id"])
                    if directory in self._cancellations:
                        if meta and not meta.get("deleted"):
                            self._update(directory, meta, deleted=True)
                    else:
                        shutil.rmtree(directory)
                _prune_empty_directory(parent)
        finally:
            for user_id in changed_users:
                publish_snapshot(user_id)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            for job in self._cancellations.values():
                job.event.set()

    def _llm_ready(self, *workloads: str) -> bool:
        if workloads and isinstance(self._engine, HarnessPptEngine):
            return self._models.configured(SVG_WORKLOAD)
        return all(self._models.configured(workload) for workload in workloads)

    def _availability(self) -> tuple[bool, str]:
        if self._settings.ppt_engine_mode == "harness" and not harness_sdk_available():
            return False, "ppt_harness_not_installed"
        return self._adapter.availability()

    def catalog(self) -> PresentationCatalogResponse:
        available, reason = self._availability()
        return PresentationCatalogResponse(
            available=available, unavailable_reason=reason, llm_ready=self._llm_ready(OUTLINE_WORKLOAD, SVG_WORKLOAD),
            presets=list(PRESETS), visual_styles=list(VISUAL_STYLES), modes=list(MODES),
            default_preset_id=DEFAULT_PRESET_ID, max_slides=self._settings.ppt_master_max_slides,
            supports_notebook_retrieval=isinstance(self._engine, HarnessPptEngine),
            retrieval_levels=list(RETRIEVAL_LEVELS), default_retrieval_level=DEFAULT_RETRIEVAL_LEVEL,
        )

    def _check_capacity(self, user_id: str, *workloads: str) -> None:
        if self._closed or not self._availability()[0] or not self._llm_ready(*workloads):
            raise PresentationUnavailable
        if self._active[user_id] >= MAX_ACTIVE_JOBS_PER_USER:
            raise PresentationBusy

    def _update(self, directory: Path, meta: dict, **fields) -> None:
        meta.update(fields, updated_at=_now())
        _write(directory, meta)

    def _launch(self, directory: Path, meta: dict, source: dict | None = None) -> PresentationDetail:
        user_id = meta["user_id"]
        event = threading.Event()
        self._active[user_id] += 1
        self._cancellations[directory] = _ActiveJob(user_id, event)
        try:
            background_jobs.submit(self._run, directory, meta, event, source, name="presentation_generation")
        except Exception:
            self._release(user_id, directory)
            self._update(
                directory, meta, status="failed", stage="failed", error_code="not_started",
                user_message="未能启动演示文稿生成，请稍后重试。",
                slides=[], preview_paths={}, preview_hashes={},
            )
        return PresentationDetail.model_validate(meta)

    def _release(self, user_id: str, directory: Path) -> None:
        del self._cancellations[directory]
        self._active[user_id] -= 1
        if not self._active[user_id]:
            del self._active[user_id]

    def start_from_answer(
        self, *, notebook_id: str, user_id: str, answer_source: dict,
        req: PresentationCreateFromAnswerRequest,
    ) -> PresentationDetail:
        config = resolve_style_config(req, max_slides=self._settings.ppt_master_max_slides)
        source_materials = PresentationSourceMaterials(
            question=answer_source.get("question", ""),
            answer=answer_source.get("answer", ""),
            citations=[
                PresentationSourceCitation(**{
                    field: value for field in PresentationSourceCitation.model_fields
                    if isinstance(value := citation.get(field), str)
                })
                for citation in answer_source.get("citations", []) if isinstance(citation, dict)
            ],
        )
        with self._lock:
            if notebook_id in self._purging_notebooks:
                raise PresentationNotFound
            self._check_capacity(user_id, OUTLINE_WORKLOAD, SVG_WORKLOAD)
            presentation_id = f"ppt-{uuid4().hex}"
            directory = self._directory(notebook_id, presentation_id)
            (directory / "workspace").mkdir(parents=True)
            now = _now()
            detail = PresentationDetail(
                id=presentation_id, notebook_id=notebook_id, answer_id=req.answer_id, title="演示文稿",
                status="planning", stage="planning", completed_pages=0, total_pages=0,
                style_config=config, created_at=now, updated_at=now, run_started_at=now,
                source_materials=source_materials,
            )
            meta = {**detail.model_dump(mode="json"), "user_id": user_id}
            try:
                _write(directory, meta)
            except OSError:
                shutil.rmtree(directory)
                raise
            detail = self._launch(directory, meta, answer_source)
        publish_snapshot(user_id)
        return detail

    def list_for_notebook(
        self, notebook_id: str, user_id: str, *, answer_id: str = "",
    ) -> list[PresentationSummary]:
        with self._lock:
            parent = self._directory(notebook_id, "_").parent
            jobs = []
            for path in parent.glob("*/meta.json"):
                try:
                    _, meta = self._owned(notebook_id, path.parent.name, user_id)
                except PresentationNotFound:
                    continue
                if not answer_id or meta["answer_id"] == answer_id:
                    jobs.append(PresentationSummary.model_validate(meta))
            return sorted(jobs, key=lambda job: (job.created_at, job.id), reverse=True)

    def pending_items(
        self, user_id: str, notebook_names: Mapping[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        if not notebook_names:
            return []
        cutoff = (datetime.now(timezone.utc) - _BELL_TERMINAL_WINDOW).isoformat()
        jobs = []
        with self._lock:
            for notebook_id in notebook_names:
                try:
                    parent = self._directory(notebook_id, "_").parent
                except PresentationNotFound:
                    continue
                for path in parent.glob("*/meta.json"):
                    try:
                        _, meta = self._owned(notebook_id, path.parent.name, user_id)
                    except PresentationNotFound:
                        continue
                    state = meta["status"]
                    if state in _ACTIVE or state == "outline_ready" or (
                        state in {"done", "failed"} and meta["updated_at"] >= cutoff
                    ):
                        jobs.append(meta)
        jobs.sort(key=lambda meta: (meta["updated_at"], meta["id"]), reverse=True)
        return [
            {
                "type": "presentation",
                "presentation_id": meta["id"],
                "notebook_id": meta["notebook_id"],
                "notebook_name": notebook_names[meta["notebook_id"]],
                "answer_id": meta["answer_id"],
                "title": meta["title"] or "演示文稿",
                "state": meta["status"],
                "stage": meta["stage"],
                "progress": {"done": meta["completed_pages"], "total": meta["total_pages"]},
                "user_message": meta["user_message"] if meta["status"] == "failed" else "",
            }
            for meta in jobs[:_BELL_MAX_ITEMS]
        ]

    def get(self, notebook_id: str, presentation_id: str, user_id: str) -> PresentationDetail:
        with self._lock:
            _, meta = self._owned(notebook_id, presentation_id, user_id)
            return PresentationDetail.model_validate(meta)

    def confirm_outline(
        self, notebook_id: str, presentation_id: str, user_id: str, update: PresentationOutlineUpdateRequest,
    ) -> PresentationDetail:
        with self._lock:
            directory, meta = self._owned(notebook_id, presentation_id, user_id)
            if meta["status"] != "outline_ready":
                raise PresentationConflict
            self._check_capacity(user_id, OUTLINE_WORKLOAD, SVG_WORKLOAD)
            outline = self._checked_outline(directory, update, meta["outline"]["palette"])
            config = PresentationStyleConfig.model_validate(meta["style_config"])
            self._update(
                directory, meta, status="generating", stage="drawing", title=outline.title,
                total_pages=len(outline.slides), outline=outline.model_dump(mode="json"),
                outline_confirmed=True, slides=_initial_slides(outline, config), run_started_at=_now(),
            )
            detail = self._launch(directory, meta)
        publish_snapshot(user_id)
        return detail

    def retry(self, notebook_id: str, presentation_id: str, user_id: str) -> PresentationDetail:
        with self._lock:
            directory, meta = self._owned(notebook_id, presentation_id, user_id)
            if meta["status"] not in {"failed", "cancelled"} or directory in self._cancellations:
                raise PresentationConflict("cannot_retry")
            self._check_capacity(user_id, OUTLINE_WORKLOAD, SVG_WORKLOAD)

            outline = meta.get("outline")
            workspace = directory / "workspace"
            images = workspace / "images"
            has_reusable_outline = (
                isinstance(outline, dict) and bool(outline.get("slides"))
                and not workspace.is_symlink() and not images.is_symlink()
                and all(
                    Path(ref).name == ref and (images / ref).is_file() and not (images / ref).is_symlink()
                    for slide in outline["slides"] for ref in slide.get("image_refs", [])
                )
            )
            slides = []
            completed_pages = 0
            reopen_outline = False
            if has_reusable_outline:
                config = PresentationStyleConfig.model_validate(meta["style_config"])
                if config.generation_flow == "outline_first" and meta.get("outline_confirmed") is False:
                    self._update(
                        directory, meta, status="outline_ready", stage="outline_ready",
                        completed_pages=0, total_pages=len(outline["slides"]), outline=outline,
                        error_code="", user_message="", download_ready=False, slides=[],
                        pptx_filename="", pptx_path="", preview_paths={}, preview_hashes={},
                        revision_notice="", activity_log=[],
                    )
                    detail = PresentationDetail.model_validate(meta)
                    reopen_outline = True
                else:
                    outline_model = PresentationOutline.model_validate(outline)
                    slides = _initial_slides(outline_model, config)
                    workspace.mkdir(parents=True, exist_ok=True)
                    preserved = (
                        self._engine.prepare_resumable_workspace(workspace, config, outline_model)
                        if isinstance(self._engine, HarnessPptEngine) else None
                    )
                    if preserved is not None:
                        _, valid_names = preserved
                        completed_pages = len(valid_names)
                        staged_source_materials = meta.get("staged_source_materials")
                    else:
                        staged_source_materials = None
                        for child in workspace.iterdir():
                            if child == images:
                                continue
                            if child.is_symlink() or not child.is_dir():
                                child.unlink()
                            else:
                                shutil.rmtree(child)
                    status, stage, total_pages = "generating", "drawing", len(outline["slides"])
            else:
                staged_source_materials = None
                if workspace.is_symlink():
                    workspace.unlink()
                else:
                    shutil.rmtree(workspace, ignore_errors=True)
                workspace.mkdir(parents=True, exist_ok=True)
                status, stage, total_pages = "planning", "planning", 0
                outline = None
            if not reopen_outline:
                self._update(
                    directory, meta, status=status, stage=stage, completed_pages=completed_pages,
                    total_pages=total_pages, outline=outline, error_code="", user_message="",
                    download_ready=False, slides=slides, pptx_filename="", pptx_path="",
                    preview_paths={}, preview_hashes={}, revision_notice="", activity_log=[],
                    staged_source_materials=staged_source_materials, run_started_at=_now(),
                )
                detail = self._launch(directory, meta, None)
        publish_snapshot(user_id)
        return detail

    def _checked_outline(
        self, directory: Path, update: PresentationOutlineUpdateRequest, palette: dict[str, str],
    ) -> PresentationOutline:
        if not 1 <= len(update.slides) <= self._settings.ppt_master_max_slides:
            raise ValueError("invalid slide count")
        allowed = {
            path.name for path in (directory / "workspace" / "images").glob("*")
            if path.is_file() and not path.is_symlink()
        }
        for number, slide in enumerate(update.slides, 1):
            if slide.page_number != number or not set(slide.image_refs) <= allowed:
                raise ValueError("invalid page number or image reference")
        return PresentationOutline(
            title=update.title, subtitle=update.subtitle, slides=identify_slides(update.slides), palette=palette,
        )

    @staticmethod
    def _framework_done(meta: dict, notice: str) -> dict:
        pages = len(meta["outline"]["slides"])
        return {
            "status": "done", "stage": "done", "total_pages": pages, "completed_pages": pages,
            "revision_notice": notice, "framework_change": None,
        }

    def update_framework(
        self, notebook_id: str, presentation_id: str, user_id: str, req: PresentationFrameworkUpdateRequest,
    ) -> PresentationDetail:
        with self._lock:
            directory, initial = self._owned(notebook_id, presentation_id, user_id)
            if initial["status"] != "done":
                raise PresentationConflict("slide_not_ready")
            if ((req.visual_style and req.visual_style not in {style.id for style in VISUAL_STYLES})
                    or (req.mode and req.mode not in {mode.id for mode in MODES})):
                raise ValueError("invalid visual style or mode")
            old_outline = PresentationOutline.model_validate(initial["outline"])
            new_outline = self._checked_outline(directory, req, old_outline.palette)
            old_config = PresentationStyleConfig.model_validate(initial["style_config"])
            new_config = old_config.model_copy(update={
                "visual_style": req.visual_style or old_config.visual_style,
                "mode": req.mode or old_config.mode,
                "canvas_format": req.canvas_format or old_config.canvas_format,
            })
            original = self._artifact(directory, initial.get("pptx_path", "")).parent.parent
            reusable = reusable_slide_paths(
                original, old_config=old_config, new_config=new_config,
                old_outline=old_outline, new_outline=new_outline,
            )
            changed = [slide for slide in new_outline.slides if slide.page_number not in reusable]
            self._check_capacity(user_id, *((SVG_WORKLOAD,) if changed else ()))
            build_id = f"framework_{uuid4().hex}"
            running = dict(initial)
            self._update(
                directory, running, status="generating", stage="updating_framework",
                completed_pages=0, total_pages=len(new_outline.slides), framework_change=build_id,
                run_started_at=_now(),
            )
            event = threading.Event()
            self._active[user_id] += 1
            self._cancellations[directory] = _ActiveJob(user_id, event)
            try:
                background_jobs.submit(
                    self._run_framework_change, directory, running, event, original,
                    old_config=old_config, new_config=new_config, old_outline=old_outline,
                    new_outline=new_outline, supplement=changed if req.supplement_from_notebook else [],
                    name="presentation_framework_revision",
                )
            except Exception:
                self._release(user_id, directory)
                self._update(directory, running, **self._framework_done(
                    initial, "未能启动本次框架调整，已保留原演示文稿，请重试。",
                ))
            detail = PresentationDetail.model_validate(running)
        publish_snapshot(user_id)
        return detail

    def _framework_evidence(
        self, initial: dict, slides: list[PresentationSlideOutline], event: threading.Event,
    ) -> tuple[dict, dict[str, list[dict]], dict | None]:
        materials = initial.get("source_materials")
        source = materials or {}
        if not materials:
            try:
                answer = self._ask_state.answer_memory_source(initial["answer_id"])
            except KeyError:
                answer = {}
            if answer.get("notebook_id") == initial["notebook_id"]:
                source = answer
        citations = list((materials or {}).get("citations", []))
        extras = {}
        for slide in slides:
            check_cancelled(event)
            try:
                if self._evidence_retriever is None:
                    raise PresentationUnavailable
                with private_model_interaction():
                    evidence = self._evidence_retriever(
                        initial["notebook_id"], _framework_retrieval_query(slide),
                        user_id=initial["user_id"], cancel_event=event,
                    )
                extras[slide.slide_id] = _supplement_citations(evidence, initial["notebook_id"], [])
                citations.extend(_supplement_citations(evidence, initial["notebook_id"], citations))
            except Exception:
                check_cancelled(event)
                raise PresentationGenerationError(
                    "supplement_failed", "未能从笔记本检索补充信息，请重试或取消勾选后再调整。",
                ) from None
        if slides and citations:
            materials = {
                **(materials or PresentationSourceMaterials(
                    question=source.get("question", ""), answer=source.get("answer", ""),
                ).model_dump(mode="json")),
                "citations": citations,
            }
        return source, extras, materials

    def _run_framework_change(
        self, directory: Path, initial: dict, event: threading.Event, original: Path, *,
        old_config: PresentationStyleConfig, new_config: PresentationStyleConfig,
        old_outline: PresentationOutline, new_outline: PresentationOutline, supplement: list[PresentationSlideOutline],
    ) -> None:
        user_id = initial["user_id"]
        workspace = directory / "workspace"
        build = workspace / "builds" / initial["framework_change"]
        updates: dict = {}
        notice = ""

        def progress(stage: str, count: int) -> None:
            with self._lock:
                check_cancelled(event)
                meta = _read(directory)
                if meta is None or meta.get("deleted"):
                    raise PresentationCancelled
                self._update(directory, meta, stage=stage, completed_pages=count)
            publish_snapshot(user_id)

        try:
            check_cancelled(event)
            if new_config.canvas_format != old_config.canvas_format:
                project = self._adapter.init_workspace(
                    build, "presentation", new_config.canvas_format, cancel_event=event,
                )
            else:
                project = self._copy_project(original, build)
            for filename in dict.fromkeys(ref for slide in new_outline.slides for ref in slide.image_refs):
                check_cancelled(event)
                shutil.copyfile(workspace / "images" / filename, project / "images" / filename)
            with model_work_scope(
                priority=ModelPriority.REPORT, actor_id=user_id,
                notebook_id=initial["notebook_id"], parent_id=initial["id"],
            ):
                source, extras, materials = self._framework_evidence(initial, supplement, event)

                def record_materials(citations: list[dict], new_image_count: int) -> None:
                    nonlocal materials
                    materials = _merge_materials(materials, citations, new_image_count)

                update_framework = self._engine.update_framework
                pptx, previews, reused = update_framework(
                    project, old_config=old_config, new_config=new_config, old_outline=old_outline,
                    new_outline=new_outline, source=source, extra_evidence_by_slide=extras,
                    event=event, progress=progress,
                    **self._notebook_options(
                        update_framework, directory, initial, event, record_materials,
                        notebook_id=initial["notebook_id"], workspace_images_dir=workspace / "images",
                    ),
                )
            old_by_id = {slide.slide_id: slide for slide in old_outline.slides}
            old_dest_rev = {item["page_number"]: item.get("revision", 0) for item in initial.get("slides", [])}
            old_page_by_id = {slide.slide_id: slide.page_number for slide in old_outline.slides if slide.slide_id}
            old_previews = initial.get("preview_paths", {})
            old_history = initial.get("slide_history", {})
            history = {}
            slides = []
            for slide in new_outline.slides:
                page = slide.page_number
                key = str(page)
                old = old_by_id.get(slide.slide_id)
                old_page = old_page_by_id.get(slide.slide_id)
                prev_dest = old_dest_rev.get(page, 0)
                revision = max(prev_dest, old_dest_rev.get(old_page, 0)) + 1
                if reused[page] and old_page == page:
                    try:
                        previous_preview = self._artifact(directory, old_previews.get(key, ""))
                    except PresentationNotFound:
                        previous_preview = None
                    preview = previews.get(page)
                    if (preview is None and previous_preview is None) or (
                        preview is not None and previous_preview is not None
                        and _preview_hash(preview) == _preview_hash(previous_preview)
                    ):
                        revision = prev_dest
                if (old is not None and old.page_number == page and old.speaker_notes == slide.speaker_notes
                        and reused[page] and old_history.get(key)):
                    history[key] = old_history[key]
                slides.append(PresentationSlidePreview(
                    page_number=page, title=slide.title, role=slide.role, has_preview=page in previews,
                    speaker_notes=slide.speaker_notes if new_config.with_notes else "",
                    revision=revision,
                    can_revert=key in history,
                ).model_dump(mode="json"))
            updates = {
                "outline": new_outline.model_dump(mode="json"), "style_config": new_config.model_dump(mode="json"),
                "title": new_outline.title, "slides": slides, "source_materials": materials,
                "pptx_filename": f"{new_outline.title}.pptx", "pptx_path": str(pptx.relative_to(directory)),
                "preview_paths": {str(number): str(path.relative_to(directory)) for number, path in previews.items()},
                "slide_history": history, "previous_project": str(original.relative_to(directory)),
            }
        except PresentationCancelled:
            notice = _FRAMEWORK_CANCELLED
        except PresentationGenerationError as exc:
            notice = f"已保留原演示文稿。{exc.message}"
        except PptMasterToolError as exc:
            reason = TOOL_TIMEOUT_MESSAGE if "timeout" in str(exc) else "处理演示文稿时出错，请重试或联系管理员。"
            notice = f"已保留原演示文稿。{reason}"
        except Exception:
            notice = "本次框架调整未完成，已保留原演示文稿，请重试。"
            _logger.warning("presentation_framework_change_failed")

        with self._lock:
            try:
                meta = _read(directory)
                if self._is_deleted(directory, meta):
                    self._discard_deleted_job(directory)
                    return
                if meta is None:
                    shutil.rmtree(build, ignore_errors=True)
                    return
                if event.is_set():
                    notice = _FRAMEWORK_CANCELLED
                if not notice:
                    try:
                        updated = {**meta, **updates}
                        self._update(directory, updated, **self._framework_done(updated, ""))
                    except OSError:
                        notice = "未能保存本次框架调整，已保留原演示文稿，请重试。"
                if notice:
                    shutil.rmtree(build, ignore_errors=True)
                    self._update(directory, meta, **self._framework_done(meta, notice))
                else:
                    for key in meta.get("slide_history", {}).keys() - updates["slide_history"].keys():
                        shutil.rmtree(self._history_dir(workspace, int(key)), ignore_errors=True)
                    self._discard_previous_project(directory, meta)
            finally:
                self._release(user_id, directory)
        publish_snapshot(user_id)

    @staticmethod
    def _copy_project(original: Path, build: Path) -> Path:
        project = build / original.name
        shutil.copytree(original, project, ignore=shutil.ignore_patterns("exports", "svg_final", "preview", "validation"))
        (project / "exports").mkdir()
        (project / "validation").mkdir()
        return project

    @staticmethod
    def _discard_previous_project(directory: Path, meta: dict) -> None:
        # Retain one previous project for downloads that resolved its path before publication.
        if previous := meta.get("previous_project"):
            path = directory / previous
            builds = directory / "workspace" / "builds"
            shutil.rmtree(path.parent if path.parent.parent == builds else path, ignore_errors=True)

    def cancel(self, notebook_id: str, presentation_id: str, user_id: str) -> PresentationDetail:
        with self._lock:
            directory, meta = self._owned(notebook_id, presentation_id, user_id)
            job = self._cancellations.get(directory)
            if job is not None:
                job.event.set()
                # The worker persists and publishes the transition to cancelled.
                return PresentationDetail.model_validate(meta)
            if meta["status"] != "outline_ready":
                return PresentationDetail.model_validate(meta)
            self._update(directory, meta, status="cancelled", stage="cancelled")
            detail = PresentationDetail.model_validate(meta)
        publish_snapshot(user_id)
        return detail

    @staticmethod
    def _history_dir(workspace: Path, page: int) -> Path:
        return workspace / "history" / f"slide_{page}"

    @staticmethod
    def _slide_done(meta: dict, notice: str) -> dict:
        return {
            "status": "done", "stage": "done", "completed_pages": meta["total_pages"],
            "revision_notice": notice, "slide_change": None,
        }

    def _begin_slide_change(
        self, directory: Path, meta: dict, page: int, *, revise: bool,
    ) -> threading.Event:
        if meta["status"] != "done":
            raise PresentationConflict("slide_not_ready")
        preview = next((slide for slide in meta["slides"] if slide["page_number"] == page), None)
        if preview is None:
            raise PresentationNotFound
        if not revise and not meta.get("slide_history", {}).get(str(page)):
            raise PresentationConflict("no_slide_history")
        self._check_capacity(meta["user_id"], *((SVG_WORKLOAD,) if revise else ()))
        token = datetime.now(timezone.utc).strftime("rev_%Y%m%dT%H%M%S%f") + "_" + uuid4().hex
        self._update(
            directory, meta, status="generating", stage="revising", completed_pages=page - 1,
            slide_change={"id": token, "page": page, "revise": revise}, run_started_at=_now(),
        )
        event = threading.Event()
        self._active[meta["user_id"]] += 1
        self._cancellations[directory] = _ActiveJob(meta["user_id"], event)
        return event

    def revise_slide(
        self, notebook_id: str, presentation_id: str, user_id: str, page_number: int,
        req: PresentationSlideReviseRequest,
    ) -> PresentationDetail:
        with self._lock:
            directory, meta = self._owned(notebook_id, presentation_id, user_id)
            event = self._begin_slide_change(directory, meta, page_number, revise=True)
            try:
                background_jobs.submit(
                    self._run_slide_change, directory, meta, event, req, name="presentation_slide_revision",
                )
            except Exception:
                self._release(user_id, directory)
                self._update(directory, meta, **self._slide_done(
                    meta, "未能启动本次单页修改，已保留原幻灯片，请重试。",
                ))
            detail = PresentationDetail.model_validate(meta)
        publish_snapshot(user_id)
        return detail

    def revert_slide(
        self, notebook_id: str, presentation_id: str, user_id: str, page_number: int,
    ) -> PresentationDetail:
        with self._lock:
            directory, meta = self._owned(notebook_id, presentation_id, user_id)
            event = self._begin_slide_change(directory, meta, page_number, revise=False)
        return self._run_slide_change(directory, meta, event, None)

    def _revise_project(
        self, project: Path, directory: Path, initial: dict, req: PresentationSlideReviseRequest,
        config: PresentationStyleConfig, outline: PresentationOutline, slide, event: threading.Event,
    ) -> tuple[Path, dict[int, Path], dict | None]:
        materials = initial.get("source_materials")
        extra = []
        with model_work_scope(
            priority=ModelPriority.REPORT, actor_id=initial["user_id"],
            notebook_id=initial["notebook_id"], parent_id=initial["id"],
        ):
            if req.supplement_from_notebook:
                try:
                    if self._evidence_retriever is None:
                        raise PresentationUnavailable
                    with private_model_interaction():
                        evidence = self._evidence_retriever(
                            initial["notebook_id"], req.supplement_query.strip() or req.instruction,
                            user_id=initial["user_id"], cancel_event=event,
                        )
                    citations = (materials or {}).get("citations", [])
                    extra = _supplement_citations(evidence, initial["notebook_id"], citations)
                    if extra:
                        materials = {
                            **(materials or PresentationSourceMaterials().model_dump(mode="json")),
                            "citations": [*citations, *extra],
                        }
                except Exception:
                    check_cancelled(event)
                    raise PresentationGenerationError(
                        "supplement_failed", "未能从笔记本检索补充信息，请重试或取消勾选后再修改。",
                    ) from None
            check_cancelled(event)

            def record_materials(citations: list[dict], new_image_count: int) -> None:
                nonlocal materials
                materials = _merge_materials(materials, citations, new_image_count)

            revise_slide = self._engine.revise_slide
            pptx = revise_slide(
                project, slide=slide, config=config, outline=outline, source_materials=materials or {},
                current_svg=(project / "svg_output" / slide_name(slide)).read_text(encoding="utf-8"),
                instruction=req.instruction, extra_evidence=extra, event=event,
                **self._notebook_options(
                    revise_slide, directory, initial, event, record_materials, notebook_id=initial["notebook_id"],
                    workspace_images_dir=directory / "workspace" / "images",
                ),
            )
        return pptx, self._engine.preview_paths(project, outline), materials

    def _run_slide_change(
        self, directory: Path, initial: dict, event: threading.Event, req: PresentationSlideReviseRequest | None,
    ) -> PresentationDetail:
        change = initial["slide_change"]
        user_id = initial["user_id"]
        page = change["page"]
        page_key = str(page)
        workspace = directory / "workspace"
        build = workspace / "builds" / change["id"]
        history_dir = self._history_dir(workspace, page)
        history = list(initial.get("slide_history", {}).get(page_key, []))
        snapshot = history_dir / (change["id"] if req is not None else history[-1])
        updates: dict = {}
        discard = []
        notice = ""
        try:
            check_cancelled(event)
            original = self._artifact(directory, initial.get("pptx_path", "")).parent.parent
            outline = PresentationOutline.model_validate(initial["outline"])
            config = PresentationStyleConfig.model_validate(initial["style_config"])
            slide = next(slide for slide in outline.slides if slide.page_number == page)
            name = slide_name(slide)
            svg = Path("svg_output") / name
            note = Path("notes") / Path(name).with_suffix(".md")
            if req is not None:
                snapshot.mkdir(parents=True)
                shutil.copyfile(original / svg, snapshot / name)
                _copy_note(original / note, snapshot / note.name)
            project = self._copy_project(original, build)
            if req is not None:
                pptx, previews, materials = self._revise_project(
                    project, directory, initial, req, config, outline, slide, event,
                )
                history.append(snapshot.name)
                discard = history[:-_SLIDE_HISTORY_LIMIT]
                history = history[-_SLIDE_HISTORY_LIMIT:]
                updates["source_materials"] = materials
            else:
                shutil.copyfile(snapshot / name, project / svg)
                _copy_note(snapshot / note.name, project / note)
                pptx, previews = self._engine.recompile_deck(project, config=config, outline=outline, event=event)
                discard = [history.pop()]
            if config.with_notes and (project / note).is_file():
                speaker_notes = (project / note).read_text(encoding="utf-8")
                if speaker_notes != slide.speaker_notes:
                    slide.speaker_notes = speaker_notes
                    updates["outline"] = outline.model_dump(mode="json")
            updates.update(
                pptx_path=str(pptx.relative_to(directory)),
                preview_paths={str(number): str(path.relative_to(directory)) for number, path in previews.items()},
                slides=[
                    {**item, "revision": item.get("revision", 0) + 1, "can_revert": bool(history),
                     "speaker_notes": slide.speaker_notes if config.with_notes else ""}
                    if item["page_number"] == page else item for item in initial["slides"]
                ],
                slide_history={**initial.get("slide_history", {}), page_key: history},
                previous_project=str(original.relative_to(directory)),
            )
        except PresentationCancelled:
            notice = _REVISION_CANCELLED
        except PresentationGenerationError as exc:
            notice = f"已保留原幻灯片。{exc.message}"
        except PptMasterToolError as exc:
            reason = TOOL_TIMEOUT_MESSAGE if "timeout" in str(exc) else "处理幻灯片时出错，请重试或联系管理员。"
            notice = f"已保留原幻灯片。{reason}"
        except Exception:
            notice = "本次单页修改未完成，已保留原幻灯片，请重试。"
            _logger.warning("presentation_slide_change_failed")

        with self._lock:
            try:
                meta = _read(directory)
                if self._is_deleted(directory, meta):
                    self._discard_deleted_job(directory)
                    raise PresentationNotFound
                if meta is None:
                    raise PresentationNotFound
                if event.is_set():
                    notice = _REVISION_CANCELLED
                if not notice:
                    try:
                        updated_meta = dict(meta)
                        self._update(directory, updated_meta, **self._slide_done(meta, ""), **updates)
                        meta = updated_meta
                    except OSError:
                        notice = "未能保存本次调整，已保留原幻灯片，请重试。"
                if notice:
                    shutil.rmtree(build, ignore_errors=True)
                    if req is not None:
                        shutil.rmtree(snapshot, ignore_errors=True)
                    self._update(directory, meta, **self._slide_done(
                        meta, notice if req is not None else meta.get("revision_notice", ""),
                    ))
                else:
                    for revision in discard:
                        shutil.rmtree(history_dir / revision, ignore_errors=True)
                    self._discard_previous_project(directory, initial)
                detail = PresentationDetail.model_validate(meta)
            finally:
                self._release(user_id, directory)
        publish_snapshot(user_id)
        if notice and req is None:
            raise PresentationConflict("revert_failed")
        return detail

    def delete(self, notebook_id: str, presentation_id: str, user_id: str) -> None:
        with self._lock:
            directory, meta = self._owned(notebook_id, presentation_id, user_id)
            job = self._cancellations.get(directory)
            if job is None:
                shutil.rmtree(directory)
            else:
                # The worker may still be writing. Hide the job immediately,
                # then reap its directory after the worker leaves the toolchain.
                self._update(directory, meta, deleted=True)
                job.event.set()
        publish_snapshot(user_id)

    @staticmethod
    def _artifact(directory: Path, relative: str) -> Path:
        if not relative or Path(relative).is_absolute():
            raise PresentationNotFound
        path = (directory / relative).resolve()
        if not path.is_relative_to(directory) or not path.is_file():
            raise PresentationNotFound
        return path

    def slide_preview_path(self, notebook_id: str, presentation_id: str, user_id: str, page_number: int) -> Path:
        with self._lock:
            directory, meta = self._owned(notebook_id, presentation_id, user_id)
            return self._artifact(directory, meta.get("preview_paths", {}).get(str(page_number), ""))

    def pptx_download_info(self, notebook_id: str, presentation_id: str, user_id: str) -> tuple[Path, str]:
        with self._lock:
            directory, meta = self._owned(notebook_id, presentation_id, user_id)
            if meta["status"] != "done" and not meta.get("framework_change"):
                raise PresentationNotFound
            return self._artifact(directory, meta.get("pptx_path", "")), meta["pptx_filename"]

    def _run(self, directory: Path, initial: dict, event: threading.Event, source: dict | None) -> None:
        def progress(stage: str, count: int, message: str = "", previews: dict[int, Path] | None = None) -> None:
            with self._lock:
                check_cancelled(event)
                meta = _read(directory)
                if meta is None or meta.get("deleted"):
                    raise PresentationCancelled
                activity_log = _activity_entry(meta, stage, message)
                stage = stage or meta["stage"]
                previews_changed = False
                if previews:
                    paths = meta.setdefault("preview_paths", {})
                    hashes = meta.setdefault("preview_hashes", {})
                    for slide in meta["slides"]:
                        if (path := previews.get(slide["page_number"])) is None:
                            continue
                        key = str(slide["page_number"])
                        relative = str(path.relative_to(directory))
                        digest = _preview_hash(path)
                        if slide["has_preview"] and (paths.get(key), hashes.get(key)) == (relative, digest):
                            continue
                        if key in hashes and hashes[key] != digest:
                            slide["revision"] += 1
                        slide["has_preview"] = True
                        paths[key] = relative
                        hashes[key] = digest
                        previews_changed = True
                if not previews_changed and (stage, count, activity_log) == (
                    meta["stage"], meta["completed_pages"], meta.get("activity_log", []),
                ):
                    return
                self._update(directory, meta, stage=stage, completed_pages=count, activity_log=activity_log)
            publish_snapshot(initial["user_id"])

        updates: dict = {}
        try:
            with model_work_scope(
                priority=ModelPriority.REPORT, actor_id=initial["user_id"],
                notebook_id=initial["notebook_id"], parent_id=initial["id"],
            ):
                updates = self._execute(directory, initial, event, source, progress)
        except PresentationCancelled:
            updates = {"status": "cancelled", "stage": "cancelled"}
        except PresentationGenerationError as exc:
            updates = {
                "status": "failed", "stage": "failed", "error_code": exc.code, "user_message": exc.message,
            }
        except PptMasterToolError as exc:
            code, message = (
                ("tool_timeout", TOOL_TIMEOUT_MESSAGE) if "timeout" in str(exc) else (
                    "presentation_tool_failed", "演示文稿生成失败，请稍后重试，或调整大纲后重新生成。",
                )
            )
            _logger.warning("presentation_generation_failed reason=%s", code)
            updates = {"status": "failed", "stage": "failed", "error_code": code, "user_message": message}
        except Exception:
            _logger.warning("presentation_generation_failed reason=generation_failed")
            updates = {
                "status": "failed", "stage": "failed", "error_code": "generation_failed",
                "user_message": "演示文稿生成失败，请稍后重试，或调整大纲后重新生成。",
            }
        finally:
            changed = False
            with self._lock:
                try:
                    meta = _read(directory)
                    if self._is_deleted(directory, meta):
                        self._discard_deleted_job(directory)
                    elif meta is not None and event.is_set():
                        self._update(directory, meta, status="cancelled", stage="cancelled",
                                     slides=[], preview_paths={}, preview_hashes={})
                        changed = True
                    elif meta is not None and updates:
                        if updates["status"] in {"failed", "cancelled"}:
                            updates.update(slides=[], preview_paths={}, preview_hashes={})
                        self._update(directory, meta, **updates)
                        changed = True
                except OSError:
                    _logger.error("presentation_state_write_failed")
                finally:
                    self._release(initial["user_id"], directory)
            if changed:
                publish_snapshot(initial["user_id"])

    def _execute(self, directory: Path, initial: dict, event: threading.Event, source: dict | None,
                 progress) -> dict:
        check_cancelled(event)
        workspace = directory / "workspace"
        notebook_id = initial["notebook_id"]
        config = PresentationStyleConfig.model_validate(initial["style_config"])
        materials = initial.get("staged_source_materials") or initial.get("source_materials")
        if source is None:
            try:
                source = self._ask_state.answer_memory_source(initial["answer_id"])
            except KeyError:
                source = {}
            if source.get("notebook_id") != notebook_id:
                if initial["status"] == "planning" or not isinstance(materials, dict):
                    raise PresentationGenerationError("answer_missing", "原回答已无法读取，请从问答记录重新发起生成。")
                source = {**materials, "notebook_id": notebook_id}

        persist_staged_materials = initial["status"] != "planning"

        def record_materials(citations: list[dict], new_image_count: int) -> None:
            nonlocal materials
            updated = _merge_materials(materials, citations, new_image_count)
            if updated is materials:
                return
            materials = updated
            if not persist_staged_materials:
                return
            with self._lock:
                meta = _read(directory)
                if meta is None or meta.get("deleted"):
                    return
                self._update(directory, meta, staged_source_materials=materials)

        if initial["status"] == "planning":
            plan = self._engine.plan
            outline = plan(
                workspace, notebook_id, source, config, event, progress=progress,
                **self._notebook_options(plan, directory, initial, event, record_materials),
            )
            planned = {
                "outline": outline.model_dump(mode="json"), "title": outline.title,
                "total_pages": len(outline.slides),
            }
            if materials is not None:
                materials = {
                    **materials,
                    "image_count": sum(path.is_file() for path in (workspace / "images").iterdir()),
                }
                planned["source_materials"] = materials
            if config.generation_flow == "outline_first":
                return {**planned, "status": "outline_ready", "stage": "outline_ready", "outline_confirmed": False}
            with self._lock:
                check_cancelled(event)
                meta = _read(directory)
                if meta is None or meta.get("deleted"):
                    raise PresentationCancelled
                self._update(directory, meta, **planned, status="generating", stage="drawing",
                             outline_confirmed=True, slides=_initial_slides(outline, config))
            publish_snapshot(initial["user_id"])
            persist_staged_materials = True
        else:
            outline = PresentationOutline.model_validate(initial["outline"])
        generate = self._engine.generate
        options = self._notebook_options(generate, directory, initial, event, record_materials, notebook_id=notebook_id)
        if options and materials is not None:
            source = {**source, "citations": materials["citations"]}
        pptx, previews = generate(workspace, source, config, outline, event, progress, **options)
        with self._lock:
            check_cancelled(event)
            meta = _read(directory)
            if meta is None or meta.get("deleted"):
                raise PresentationCancelled
        slides = meta["slides"]
        hashes = meta.get("preview_hashes", {})
        for slide in slides:
            number = slide["page_number"]
            path = previews.get(number)
            if path is not None and (digest := hashes.get(str(number))) is not None and _preview_hash(path) != digest:
                slide["revision"] += 1
            slide["has_preview"] = path is not None
        return {
            "status": "done", "stage": "done", "download_ready": True,
            "pptx_filename": f"{outline.title}.pptx", "pptx_path": str(pptx.relative_to(directory)),
            "preview_paths": {str(number): str(path.relative_to(directory)) for number, path in previews.items()},
            "preview_hashes": {},
            "slides": slides,
            "source_materials": materials,
            "staged_source_materials": None,
        }
