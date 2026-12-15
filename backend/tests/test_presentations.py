from __future__ import annotations

import io
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree as ET

import pytest
import yaml
from fastapi.testclient import TestClient
from PIL import Image
from pptx import Presentation

from app.api import deps
from app.core.config import Settings, get_settings
from app.core.llm_logging import model_interaction_is_private
from app.core.request_context import reset_request_user, set_request_user
from app.main import create_app
from app.models.ask import (
    ASK_QUESTION_MAX_CHARS,
    AnswerAnchor,
    AskEvidence,
    AskEvidenceItem,
    AskResponse,
    Citation,
    CitationImage,
)
from app.models.identity import UserProfile
from app.models.presentations import (
    PresentationCreateFromAnswerRequest,
    PresentationOutline,
    PresentationSlideOutline,
    PresentationStyleConfig,
)
from app.repositories.ports import UploadedSourceFile
from app.services import background_jobs
from app.services.knowhow.assets import AssetService
from app.services.model_circuit_breaker import ServiceCircuitBreaker
from app.services.model_provider import RuntimeModelProvider
from app.services.model_registry import SystemModelServiceRegistry
from app.services.model_work import MalformedModelResponse, ModelProviderError
from app.services.pending_bus import pending_bus
from app.services.presentations import harness_engine, harness_worker
from app.services.presentations.adapter import (
    PptMasterAdapter,
    PptMasterToolError,
    PresentationCancelled,
    SvgQualityCheckResult,
)
from app.services.presentations.engine import (
    SVG_WORKLOAD,
    PptGenerationEngine,
    PresentationGenerationError,
    _normalize_and_validate_svg,
    _repair_hints,
    slide_name,
)
from app.services.presentations.harness_engine import HarnessPptEngine
from app.services.presentations.jobs import PresentationJobs, PresentationNotFound, PresentationUnavailable
from app.services.presentations.notebook_bridge import (
    MAX_NOTEBOOK_IMAGE_FETCHES_PER_RUN,
    MAX_NOTEBOOK_SEARCHES_PER_RUN,
    MAX_QUERY_CHARS,
    NotebookRetrievalBridge,
)
from app.services.sqlite_repository import SQLiteRepository
from app.services.startup_warmup import _recover_presentations
from tests.answer_owner_testkit import save_owned_answer
from tests.child_env_testkit import BYTECODE_ENV

_WAIT = 5
_PPTX_TYPE = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
_OVERLAP_ERROR = "heading overlap with the adjacent group"
_TEST_HARNESS_KEY = "dummy-presentation-api-key"


@pytest.mark.parametrize(("mode", "installed", "engine_type"), [
    ("auto", True, HarnessPptEngine),
    ("auto", False, PptGenerationEngine),
    ("legacy", True, PptGenerationEngine),
    ("harness", False, HarnessPptEngine),
])
def test_presentation_runtime_selects_configured_engine(monkeypatch, mode, installed, engine_type):
    monkeypatch.setenv("PPT_ENGINE_MODE", mode)
    monkeypatch.setattr(harness_engine, "importlib", SimpleNamespace(
        util=SimpleNamespace(find_spec=lambda name: object() if installed else None),
    ))
    repo = SQLiteRepository(Settings(_env_file=None))
    try:
        jobs = repo._runtime.presentations
        assert type(jobs._engine) is engine_type
        if mode == "harness" and not installed:
            catalog = jobs.catalog()
            assert not catalog.available and catalog.unavailable_reason == "ppt_harness_not_installed"
            with pytest.raises(PresentationUnavailable):
                jobs._check_capacity("owner")
    finally:
        repo.close()


@pytest.fixture
def harness_presentation(tmp_path, monkeypatch):
    toml = tmp_path / "model-services.toml"
    toml.write_text("""
[services.presentation]
display_name = "演示文稿模型"
kind = "chat"
protocol = "openai"
base_url = "https://models.example.test/v1"
api_key_env = "PPT_TEST_MODEL_KEY"
model = "deepseek-flash"
max_concurrency = 1
context_window_tokens = 65536
max_output_tokens = 8192

[bindings]
report_section = "presentation"
query_rewrite = "presentation"
""", encoding="utf-8")
    monkeypatch.setenv("MODEL_SERVICES_CONFIG", str(toml))
    monkeypatch.setenv("MODEL_BINDINGS_STRICT", "false")
    settings = Settings(_env_file=None)
    registry = SystemModelServiceRegistry.load(settings, environ={"PPT_TEST_MODEL_KEY": _TEST_HARNESS_KEY})
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    config = PresentationStyleConfig(
        preset_id="engineering_blueprint", visual_style="engineering_blueprint", mode="argument",
        canvas_format="ppt169", page_range="auto", generation_flow="direct",
        with_notes=True, native_charts_and_tables=True,
    )
    outline = PresentationOutline.model_validate({"title": "演示文稿", "slides": [
        {"page_number": 1, "slide_id": "first", "role": "cover", "title": "封面", "speaker_notes": "第一段"},
        {"page_number": 2, "slide_id": "second", "title": "内容", "speaker_notes": "第二段"},
    ]})
    adapter = _Adapter()
    adapter.skill_dir = tmp_path / "skills" / "ppt-master"
    adapter.skill_dir.mkdir(parents=True)
    (adapter.skill_dir / "SKILL.md").write_text("ppt-master", encoding="utf-8")
    source = {"question": "何时生效？", "answer": "立即生效", "citations": [{"quoted_span": "立即生效"}]}
    return SimpleNamespace(
        workspace=workspace, settings=settings, registry=registry, adapter=adapter,
        config=config, outline=outline, source=source, event=threading.Event(),
        engine=lambda runner, evidence_retriever=None: HarnessPptEngine(
            settings=settings, models=SimpleNamespace(registry=registry), adapter=adapter,
            source_files=SimpleNamespace(storage_dir=tmp_path),
            sources=SimpleNamespace(image_asset_rows=lambda _ids: []), asset_reader=None,
            runner=runner, evidence_retriever=evidence_retriever,
        ),
    )


def test_harness_plan_reads_toml_and_filters_worker_environment(harness_presentation, monkeypatch):
    job = harness_presentation
    for key in ("DATABASE_URL", "JWT_SECRET", "MINIO_SECRET_KEY", "UNRELATED_PARENT_SECRET",
                "PYTHONPATH", "DEEPSEEK_API_KEY"):
        monkeypatch.setenv(key, "parent-secret")
    homes = []
    progress = []

    def run(request, env, event, activity):
        assert event is job.event
        assert request["model"] == "deepseek-flash"
        assert request["provider"] == "deepseek-official"
        assert env["DEEPSEEK_BASE_URL"] == "https://models.example.test/v1"
        assert env["DEEPSEEK_API_KEY"] == _TEST_HARNESS_KEY
        assert env["PYTHONDONTWRITEBYTECODE"] == "1"
        assert env["DSH_PERMISSION_MODE"] == "workspace-write"
        assert request["request_timeout_seconds"] == 3600.0
        assert request["idle_timeout_seconds"] == 300.0
        assert "parent-secret" not in env.values()
        assert Path(env["PYTHONPATH"]).name == "backend"
        assert _TEST_HARNESS_KEY not in json.dumps(request)
        homes.append(Path(request["dsh_home"]))
        assert homes[-1].is_dir() and homes[-1].is_relative_to(job.workspace)
        patch = Path(request["patches"][0]).read_text(encoding="utf-8")
        assert str(job.adapter.skill_dir.parent) in patch
        assert "- id: tool-web\n  disabled: true\n" in patch
        assert "plan_brief.md" in request["prompt"]
        brief = (job.workspace / "plan_brief.md").read_text(encoding="utf-8")
        assert "outline.json" in brief and job.config.visual_style in brief
        materials = json.loads((job.workspace / "source_materials.json").read_text(encoding="utf-8"))
        assert materials == {**job.source, "images": []}
        outline = job.outline.model_dump(mode="json")
        outline["slides"][0].update({"image_refs": ["unlisted.png"], "page_number": 4})
        activity("", "正在阅读 ppt-master 规范与视觉风格文档")
        activity("planning", "正在写入演示文稿大纲（outline.json）")
        (job.workspace / "outline.json").write_text(json.dumps(outline), encoding="utf-8")
        return "not JSON"

    result = job.engine(run).plan(job.workspace, "notebook", job.source, job.config, job.event,
                                  progress=lambda *args: progress.append(args))
    assert progress == [
        ("", 0, "正在阅读 ppt-master 规范与视觉风格文档"),
        ("planning", 0, "正在写入演示文稿大纲（outline.json）"),
    ]
    assert [(slide.page_number, slide.title) for slide in result.slides] == [(1, "封面"), (2, "内容")]
    assert all(slide.slide_id and not slide.image_refs for slide in result.slides)
    assert not homes[0].exists()
    assert all(_TEST_HARNESS_KEY.encode() not in path.read_bytes()
               for path in job.workspace.rglob("*") if path.is_file())


@pytest.mark.parametrize("mode", ["danger-full-access", "workspace-write"])
def test_harness_skill_patch_configures_headless_permissions(harness_presentation, mode):
    job = harness_presentation
    patch = job.workspace / "skill.patch.yml"
    harness_engine._write_skill_patch(patch, job.adapter.skill_dir, permission_mode=mode)
    extensions = {item["id"]: item for item in yaml.safe_load(patch.read_text(encoding="utf-8"))}
    assert extensions["skill-filesystem"]["config"]["customSkillDirs"] == [str(job.adapter.skill_dir.parent.resolve())]
    assert extensions["sandbox-policy"]["config"]["mode"] == mode
    assert extensions["approval"]["config"]["policy"] == "never"
    assert extensions["session-telemetry-otel"]["disabled"] is True
    assert extensions["tool-web"]["disabled"] is True


@pytest.mark.process_contract
@pytest.mark.parametrize("mode", ["danger-full-access", "workspace-write"])
def test_dsh_accepts_harness_skill_patch(harness_presentation, mode):
    # The backend can run without the optional SDK, including in the standard test gate.
    if (dsh := shutil.which("dsh")) is not None:
        job = harness_presentation
        patch = job.workspace / "skill.patch.yml"
        harness_engine._write_skill_patch(patch, job.adapter.skill_dir, permission_mode=mode)
        result = subprocess.run(
            [dsh, "--profile", "sdk", "--patch", str(patch.resolve()), "--dump-config"],
            cwd=job.workspace, env={**BYTECODE_ENV, "PATH": os.defpath, "DSH_HOME": str(job.workspace / "dsh-home")},
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=_WAIT, check=False,
        )
        assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("outcome", ["success", "failure", "unavailable_link", "occupied_link"])
def test_harness_worker_uses_and_cleans_shared_skill_link(harness_presentation, monkeypatch, outcome):
    job = harness_presentation
    job.settings.ppt_harness_permission_mode = "workspace-write"
    skill_dir = job.adapter.skill_dir.resolve()
    (skill_dir / "svg_output").mkdir()
    link = job.workspace / ".ppt-master"
    if outcome == "unavailable_link":
        def deny_symlink(*args, **kwargs):
            raise OSError("symlinks unavailable")

        monkeypatch.setattr(Path, "symlink_to", deny_symlink)
    if outcome == "occupied_link":
        (link / "svg_output").mkdir(parents=True)

    def run(_request, env, _event, _activity):
        assert env["DSH_PERMISSION_MODE"] == "workspace-write"
        assert env["PYTHONDONTWRITEBYTECODE"] == "1"
        if outcome in {"unavailable_link", "occupied_link"}:
            assert Path(env["PPT_MASTER_SKILL_DIR"]) == skill_dir
        else:
            assert Path(env["PPT_MASTER_SKILL_DIR"]) == job.workspace.resolve() / link.name
            assert link.is_symlink() and link.readlink() == skill_dir
        assert not harness_engine._project_dirs(job.workspace)
        if outcome == "failure":
            raise PresentationGenerationError("tool_timeout", "超时")
        return "完成"

    engine = job.engine(run)
    if outcome == "failure":
        with pytest.raises(PresentationGenerationError, match="tool_timeout"):
            engine._run_harness(job.workspace, "brief.md", job.event)
    else:
        assert engine._run_harness(job.workspace, "brief.md", job.event) == "完成"
    assert not link.is_symlink()
    assert link.exists() is (outcome == "occupied_link")
    assert (skill_dir / "SKILL.md").read_text(encoding="utf-8") == "ppt-master"
    assert (skill_dir / "svg_output").is_dir()


@pytest.mark.parametrize(("ceiling", "slides", "budget"), [
    (3600.0, None, 3600.0), (3600.0, 0, 3600.0), (3600.0, 1, 600.0), (3600.0, 5, 1800.0),
    (3600.0, 12, 3600.0), (5400.0, 15, 4800.0), (5.0, 15, 5.0),
])
def test_harness_timeout_is_bounded_by_configured_ceiling(harness_presentation, ceiling, slides, budget):
    job = harness_presentation
    job.settings.ppt_harness_timeout_seconds = ceiling

    def run(request, _env, _event, _activity):
        assert request["request_timeout_seconds"] == budget
        assert request["idle_timeout_seconds"] == min(budget, 300.0)
        return "完成"

    assert job.engine(run)._run_harness(job.workspace, "brief.md", job.event, slide_count=slides) == "完成"


def test_harness_plan_can_use_response_and_model_override(harness_presentation):
    job = harness_presentation
    job.settings.ppt_harness_model = " override-model "

    def run(request, _env, _event, _activity):
        assert request["model"] == "override-model"
        return job.outline.model_dump_json()

    config = job.config.model_copy(update={"with_notes": False})
    outline = job.engine(run).plan(job.workspace, "notebook", job.source, config, job.event)
    assert outline.title == job.outline.title
    assert all(not slide.speaker_notes for slide in outline.slides)
    with pytest.raises(PresentationGenerationError, match="outline_json_failed"):
        job.engine(lambda *_: "invalid").plan(job.workspace, "notebook", job.source, config, job.event)


@pytest.mark.parametrize("cancel_while_queued", [False, True])
def test_harness_waits_for_the_chat_service_slot(harness_presentation, cancel_while_queued):
    job = harness_presentation
    chat_started, release_chat, worker_started = (threading.Event() for _ in range(3))

    def chat_json(*args, **kwargs):
        chat_started.set()
        assert release_chat.wait(_WAIT)
        return "{}"

    def run(*args):
        worker_started.set()
        return "完成"

    models = RuntimeModelProvider(
        job.settings, None, registry=job.registry, chat_factory=lambda _: SimpleNamespace(chat_json=chat_json),
    )
    engine = job.engine(run)
    engine._models = models
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            chat = pool.submit(models.chat(SVG_WORKLOAD).chat_json, [], {})
            try:
                assert chat_started.wait(_WAIT)
                harness = pool.submit(engine._run_harness, job.workspace, "brief.md", job.event)
                snapshot = _until(lambda: models.scheduler_snapshot("presentation"), lambda value: value.queued == 1)
                assert snapshot.active == snapshot.maximum == 1
                assert not worker_started.is_set()
                if cancel_while_queued:
                    job.event.set()
                    with pytest.raises(PresentationCancelled):
                        harness.result(timeout=_WAIT)
                    assert not worker_started.is_set()
            finally:
                release_chat.set()
            assert chat.result(timeout=_WAIT) == "{}"
            if not cancel_while_queued:
                assert harness.result(timeout=_WAIT) == "完成"
                assert worker_started.is_set()
    finally:
        models.close()


def test_harness_failures_open_the_shared_breaker(harness_presentation, monkeypatch):
    job = harness_presentation
    calls = []
    failure = PresentationCancelled()

    def run(*args):
        calls.append(None)
        raise failure

    def chat_json(*args, **kwargs):
        pytest.fail("an open breaker must reject chat before invoking the transport")

    def fail_to_launch(*args, **kwargs):
        raise OSError()

    models = RuntimeModelProvider(
        job.settings, None, registry=job.registry, chat_factory=lambda _: SimpleNamespace(chat_json=chat_json),
    )
    engine = job.engine(run)
    engine._models = models
    try:
        threshold = ServiceCircuitBreaker.TRANSIENT_THRESHOLD
        for _ in range(threshold):
            with pytest.raises(PresentationCancelled):
                engine._run_harness(job.workspace, "brief.md", job.event)
        assert models.scheduler_snapshot("presentation").breaker_state == "closed"

        with monkeypatch.context() as patch:
            patch.setattr(harness_engine, "subprocess", SimpleNamespace(
                Popen=fail_to_launch, PIPE=subprocess.PIPE, DEVNULL=subprocess.DEVNULL,
            ))
            patch.setattr(engine, "_runner", harness_engine._run_worker)
            for _ in range(threshold):
                with pytest.raises(PresentationGenerationError, match="ppt_harness_failed"):
                    engine._run_harness(job.workspace, "brief.md", job.event)
        assert models.scheduler_snapshot("presentation").breaker_state == "closed"

        failure = PresentationGenerationError("ppt_harness_failed", "模型调用失败")
        for _ in range(threshold):
            with pytest.raises(PresentationGenerationError, match="ppt_harness_failed"):
                engine._run_harness(job.workspace, "brief.md", job.event)
        assert models.scheduler_snapshot("presentation").breaker_state == "open"
        with pytest.raises(ModelProviderError) as rejected:
            models.chat(SVG_WORKLOAD).chat_json([], {})
        assert rejected.value.code == "model_service_unavailable"
        with pytest.raises(PresentationGenerationError, match="ppt_harness_failed") as rejected:
            engine._run_harness(job.workspace, "brief.md", job.event)
        assert "请稍后重试" in rejected.value.message
        assert len(calls) == 2 * threshold
    finally:
        models.close()


def _harness_svg(slide, contents: str = "") -> str:
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1280 720" lang="zh-CN" '
        f'data-pptx-page-role="{slide.role}"><text x="80" y="90">{slide.title}</text>{contents}</svg>'
    )


def _harness_project(job, *, activity=None, contents=""):
    project = job.adapter.init_workspace(job.workspace, "presentation", job.config.canvas_format)
    for slide in job.outline.slides:
        name = slide_name(slide)
        (project / "svg_output" / name).write_text(_harness_svg(slide, contents), encoding="utf-8")
        (project / "notes" / Path(name).with_suffix(".md")).write_text(slide.speaker_notes, encoding="utf-8")
        if activity:
            activity("")
            if slide.page_number == 1:
                activity("exporting")
                activity("checking")
    return project


@pytest.mark.process_contract
def test_harness_search_releases_shared_slot_and_reacquires_it(harness_presentation):
    job = harness_presentation
    worker_started, allow_search, search_finished, allow_finish, unrelated_started = (
        threading.Event() for _ in range(5)
    )

    def chat_json(messages, _schema, **kwargs):
        if messages:
            unrelated_started.set()
        else:
            assert model_interaction_is_private()
        return "{}"

    models = RuntimeModelProvider(
        job.settings, None, registry=job.registry, chat_factory=lambda _: SimpleNamespace(chat_json=chat_json),
    )

    def retrieve(_notebook, _query, *, user_id, cancel_event):
        assert models.chat("query_rewrite").chat_json([], {}, cancel_event=cancel_event) == "{}"
        return _bridge_evidence()

    def run(_request, env, _event, _activity):
        worker_started.set()
        assert allow_search.wait(_WAIT)
        assert _bridge_cli(env, "search", "--query", "检索词")["items"]
        search_finished.set()
        assert allow_finish.wait(_WAIT)
        _harness_project(job)
        return "完成"

    engine = job.engine(run, evidence_retriever=retrieve)
    engine._models = models
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            generated = pool.submit(
                engine.generate, job.workspace, job.source, job.config, job.outline, job.event,
                lambda *_, **_kwargs: None, notebook_id="notebook", user_id="user",
            )
            try:
                assert worker_started.wait(_WAIT)
                unrelated = pool.submit(models.chat(SVG_WORKLOAD).chat_json, [{"role": "user", "content": "other"}], {})
                snapshot = _until(lambda: models.scheduler_snapshot("presentation"), lambda value: value.queued == 1)
                assert snapshot.active == snapshot.maximum == 1
                assert not unrelated_started.is_set()
                allow_search.set()
                assert unrelated.result(timeout=_WAIT) == "{}"
                assert search_finished.wait(_WAIT)
                assert models.scheduler_snapshot("presentation").active == 1
            except BaseException:
                job.event.set()
                raise
            finally:
                allow_search.set()
                allow_finish.set()
            pptx, previews = generated.result(timeout=_WAIT)
            assert pptx.is_file() and previews.keys() == {1, 2}
            assert models.scheduler_snapshot("presentation").active == 0
    finally:
        models.close()


@pytest.mark.parametrize(("contents", "quality_error", "failure"), [
    ("", False, None),
    ("", True, "svg_quality_failed"),
    ("<script />", False, "svg_draw_failed"),
    ("<pattern />", False, "svg_draw_failed"),
])
def test_harness_generate_progress_and_deterministic_validation(harness_presentation, contents, quality_error, failure):
    job = harness_presentation
    if quality_error:
        job.adapter.quality_errors = {"01_cover.svg": [_OVERLAP_ERROR]}
    progress = []

    def run(request, _env, _event, activity):
        activity("exporting")
        activity("checking")
        project = _harness_project(job, activity=activity, contents=contents)
        (project / "svg_final").mkdir()
        (project / "svg_final" / "01_cover.svg").write_text("<script />", encoding="utf-8")
        activity("checking")
        activity("drawing")
        activity("exporting")
        assert "generate_brief.md" in request["prompt"]
        assert PresentationOutline.model_validate_json((job.workspace / "outline.json").read_bytes()) == job.outline
        return "完成"

    engine = job.engine(run)

    def record_progress(stage, count, message="", previews=None):
        progress.append((stage, count, message))
        if previews:
            assert not contents
            for preview in previews.values():
                assert "<script" not in preview.read_text(encoding="utf-8")

    def generate():
        return engine.generate(job.workspace, job.source, job.config, job.outline, job.event, record_progress)

    if failure:
        with pytest.raises(PresentationGenerationError, match=failure):
            generate()
        assert job.adapter.operations == (["check"] if quality_error else [])
    else:
        path, previews = generate()
        assert progress == [
            ("drawing", 1, "已完成第 1 页绘制（01_cover.svg）"),
            ("checking", 1, ""),
            ("checking", 2, "已完成第 2 页绘制（02_content.svg）"),
            ("exporting", 2, ""),
        ]
        assert job.adapter.operations == ["check", "export"]
        deck = Presentation(path)
        assert len(deck.slides) == 2
        assert deck.slides[0].notes_slide.notes_text_frame.text == "第一段"
        assert previews.keys() == {1, 2}
        assert "<script" not in previews[1].read_text(encoding="utf-8")


def test_harness_recompiles_download_after_worker_exports_a_draft(harness_presentation):
    job = harness_presentation
    first = job.outline.slides[0]

    def run(*args):
        project = _harness_project(job)
        for slide in job.outline.slides:
            svg = _normalize_and_validate_svg(_harness_svg(slide), slide, job.config.canvas_format, set())
            (project / "svg_output" / slide_name(slide)).write_text(svg, encoding="utf-8")
        draft = Presentation()
        for _ in job.outline.slides:
            slide = draft.slides.add_slide(draft.slide_layouts[6])
            slide.shapes.add_textbox(0, 0, 100, 100).text = "旧版图形"
            slide.notes_slide.notes_text_frame.text = "旧版备注"
        draft.save(project / "exports" / "presentation.pptx")
        final_svg = _harness_svg(first).replace(first.title, "最终图形")
        svg = _normalize_and_validate_svg(final_svg, first, job.config.canvas_format, set())
        (project / "svg_output" / slide_name(first)).write_text(svg, encoding="utf-8")
        return "完成"

    path, _ = job.engine(run).generate(
        job.workspace, job.source, job.config, job.outline, job.event, lambda *args, **kwargs: None,
    )
    assert job.adapter.operations == ["check", "export"]
    slide = Presentation(path).slides[0]
    assert slide.shapes[0].text == "最终图形"
    assert slide.notes_slide.notes_text_frame.text == first.speaker_notes


@pytest.mark.parametrize(("complete", "contents", "failure"), [
    (True, "", None),
    (True, "<script />", "svg_draw_failed"),
    (False, "", "tool_timeout"),
])
def test_harness_timeout_recovers_only_valid_complete_decks(harness_presentation, complete, contents, failure):
    job = harness_presentation
    job.settings.ppt_harness_max_continuations = 0

    def run(_request, _env, _event, _activity):
        project = _harness_project(job, contents=contents)
        for path in (project / "notes").glob("*.md"):
            path.unlink()
        if not complete:
            (project / "svg_output" / slide_name(job.outline.slides[-1])).unlink()
        (project / "exports" / "partial.pptx").write_bytes(b"interrupted export")
        raise PresentationGenerationError("tool_timeout", "生成超时")

    def generate():
        return job.engine(run).generate(job.workspace, job.source, job.config, job.outline, job.event,
                                        lambda *_args, **_kwargs: None)

    if failure:
        with pytest.raises(PresentationGenerationError, match=failure):
            generate()
        assert job.adapter.operations == []
    else:
        path, previews = generate()
        assert job.adapter.operations == ["check", "export"]
        deck = Presentation(path)
        assert len(deck.slides) == 2
        assert deck.slides[0].notes_slide.notes_text_frame.text == "第一段"
        assert previews.keys() == {1, 2}
        assert not (path.parent / "partial.pptx").exists()


def test_harness_revision_restores_sibling_and_cleans_brief(harness_presentation):
    job = harness_presentation
    project = _harness_project(job)
    slide, sibling = job.outline.slides
    target = project / "svg_output" / slide_name(slide)
    other = project / "svg_output" / slide_name(sibling)
    original = other.read_bytes()

    def run(request, _env, _event, _activity):
        assert Path(request["cwd"]) == project
        assert json.loads((project / "revise_context.json").read_text(encoding="utf-8"))["instruction"] == "补充细节"
        target.write_text(_harness_svg(slide, "<text>新内容</text>"), encoding="utf-8")
        other.write_text("<script />", encoding="utf-8")
        return "完成"

    deck = job.engine(run).revise_slide(
        project, slide=slide, config=job.config, outline=job.outline, source_materials=job.source,
        current_svg=target.read_text(encoding="utf-8"), instruction="补充细节", extra_evidence=[], event=job.event,
    )
    assert deck.is_file() and other.read_bytes() == original
    assert "新内容" in target.read_text(encoding="utf-8")
    assert job.adapter.operations == ["check", "export"]
    assert not list(project.glob("revise_*"))


@pytest.mark.parametrize("redraw", [False, True])
def test_harness_framework_reuses_exact_svg_bytes(harness_presentation, redraw):
    job = harness_presentation
    project = _harness_project(job)
    first, second = job.outline.slides
    original = (project / "svg_output" / slide_name(second)).read_bytes() + b"\n"
    (project / "svg_output" / slide_name(second)).write_bytes(original)
    slides = [
        second.model_copy(update={"page_number": 1}),
        first.model_copy(update={"page_number": 2, "title": "新封面" if redraw else first.title}),
    ]
    updated = job.outline.model_copy(update={"slides": slides})
    calls = []

    def run(request, _env, _event, _activity):
        calls.append(request)
        assert request["request_timeout_seconds"] == 600.0
        brief = (project / "framework_brief.md").read_text(encoding="utf-8")
        assert "02_cover.svg" in brief and "01_content.svg" not in brief
        assert "本页证据" in brief
        (project / "svg_output" / "02_cover.svg").write_text(_harness_svg(slides[1]), encoding="utf-8")
        return "完成"

    pptx, previews, reused = job.engine(run).update_framework(
        project, old_config=job.config, new_config=job.config, old_outline=job.outline, new_outline=updated,
        source=job.source, extra_evidence_by_slide={"first": [{"quoted_span": "本页证据"}]},
        event=job.event, progress=lambda *_: None,
    )
    assert bool(calls) is redraw
    assert reused == {1: True, 2: not redraw} and len(previews) == 2
    assert (project / "svg_output" / slide_name(slides[0])).read_bytes() == original
    assert pptx.is_file() and job.adapter.operations == ["check", "export"]


def test_harness_worker_streams_content_free_activity_and_closes(monkeypatch, capsys):
    request = {
        "prompt": "本次任务", "patches": ["skill.patch.yml"], "provider": "deepseek-official",
        "request_timeout_seconds": 2400.0, "idle_timeout_seconds": 300.0,
    }
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(request)))
    monkeypatch.setenv("DEEPSEEK_API_KEY", _TEST_HARNESS_KEY)
    monkeypatch.setattr(harness_worker, "monotonic", lambda: 100.0)
    monkeypatch.setattr(harness_worker, "_last_heartbeat", 0.0)
    steps = []

    class FakeHarness:
        def __init__(self, config):
            assert config.api_key == _TEST_HARNESS_KEY
            assert config.request_timeout_seconds == 2400.0
            assert not hasattr(config, "idle_timeout_seconds")
            answer = config.on_user_question(SimpleNamespace(questions=[{"id": "question"}]), threading.Event())
            assert answer["answers"][0]["custom"].startswith("不要向用户提问")

        def run(self, prompt, *, on_notification):
            assert prompt == request["prompt"]

            def notify(event):
                on_notification(SimpleNamespace(method="session.event", payload={
                    "event": event,
                }))

            def call(tool_name, **arguments):
                notify({"type": "tool/call", "name": tool_name, "arguments": json.dumps(arguments)})

            call("skill", name="ppt-master")
            call("str_replace_editor", command="view", path="/private/ppt-master/SKILL.md")
            notify({"type": "tool/result", "message": {"content": "run svg_to_pptx.py and svg_quality_checker.py"}})
            call("bash", command="cat /private/ppt-master/references/modes/science.md")
            call("bash", command='echo prefix" && python svg_to_pptx.py && "suffix')
            call("str_replace_editor", command="create", path="/private/work/outline.json",
                 file_text="svg_to_pptx.py private source material")
            call("bash", command='cd /private/work && "$PPT_MASTER_PYTHON_BIN" "$PPT_MASTER_SKILL_DIR/scripts/project_manager.py" init')
            call("bash", command="python scripts/text_measure.py calibrate .")
            call("bash", command="cat > svg_output/02_content.svg <<'SVG'\npython svg_to_pptx.py\nSVG")
            call("bash", command="python scripts/compact_svg_styles.py svg_output")
            call("bash", command="python scripts/stamp_native_fallbacks.py svg_output --write")
            call("bash", command="python scripts/svg_quality_checker.py .")
            call("str_replace_editor", command="create", path="/private/work/notes/total.md", file_text="private")
            call("bash", command="python scripts/total_md_split.py .")
            call("bash", command="python scripts/finalize_svg.py .")
            call("bash", command="python scripts/svg_to_pptx.py .")
            return SimpleNamespace(final_response="完成", finish_reason="stop")

        def close(self):
            steps.append("closed")

    monkeypatch.setitem(sys.modules, "deepseek_harness", SimpleNamespace(
        DeepSeekHarness=FakeHarness, DeepSeekHarnessConfig=SimpleNamespace,
    ))
    harness_worker.main()
    assert steps == ["closed"]
    activities = [
        ("", "正在阅读 ppt-master 规范与视觉风格文档"),
        ("planning", "正在写入演示文稿大纲（outline.json）"),
        ("drawing", "正在初始化演示文稿工作区"),
        ("drawing", "正在校准字体与排版宽度（text_measure.py）"),
        ("drawing", "正在绘制第 2 页（02_content.svg）"),
        ("drawing", "正在压缩并规范 SVG 样式（compact_svg_styles.py）"),
        ("checking", "正在同步原生图表与表格指纹（stamp_native_fallbacks.py）"),
        ("checking", "正在运行版面与图形质量检查（svg_quality_checker.py）"),
        ("exporting", "正在整理逐页演讲备注"),
        ("exporting", "正在生成最终预览图形（finalize_svg.py）"),
        ("exporting", "正在导出 PPTX 文件（svg_to_pptx.py）"),
    ]
    assert [json.loads(line) for line in capsys.readouterr().out.splitlines()] == [
        {"type": "activity", "stage": activities[0][0], "message": activities[0][1]},
        {"type": "heartbeat", "model_pending": False},
        *({"type": "activity", "stage": stage, "message": message} for stage, message in activities[1:]),
        {"type": "done", "final_response": "完成", "finish_reason": "stop"},
    ]


def test_harness_worker_throttles_heartbeats_on_non_tool_notifications(monkeypatch, capsys):
    ticks = iter([10.0, 11.0, 14.9, 15.0])
    monkeypatch.setattr(harness_worker, "monotonic", lambda: next(ticks))
    monkeypatch.setattr(harness_worker, "_last_heartbeat", 0.0)
    monkeypatch.setattr(harness_worker, "_model_pending", False)
    for payload in ({"event": {"type": "assistant/delta", "text": "private"}}, {},
                    {"event": {"type": "reasoning/delta", "text": "private"}}, {"event": {"type": "step/start"}}):
        assert harness_worker._notify(SimpleNamespace(payload=payload)) is None
    assert [json.loads(line) for line in capsys.readouterr().out.splitlines()] == [
        {"type": "heartbeat", "model_pending": False},
        {"type": "heartbeat", "model_pending": True},
    ]


@pytest.mark.parametrize("stop", ["hard_timeout", "idle_timeout", "cancel"])
def test_harness_runner_stops_worker_group_on_cancel_or_timeout(monkeypatch, tmp_path, stop):
    event = threading.Event()
    stopped = threading.Event()
    signals = []

    class Input(io.StringIO):
        def write(self, payload):
            if stop == "cancel":
                event.set()
            return super().write(payload)

    class Output(io.StringIO):
        def __iter__(self):
            assert stopped.wait(_WAIT)
            return iter(())

    proc = SimpleNamespace(pid=1234, stdin=Input(), stdout=Output(), wait=lambda timeout=None: 0, poll=lambda: None)

    def fake_launch(argv, **kwargs):
        assert argv[2:] == ["-m", "app.services.presentations.harness_worker"]
        assert kwargs["start_new_session"] and kwargs["env"] == {}
        return proc

    def kill_group(pid, signal_number):
        assert pid == proc.pid
        signals.append(signal_number)
        stopped.set()

    monkeypatch.setattr(harness_engine.subprocess, "Popen", fake_launch)
    monkeypatch.setattr(harness_engine.os, "killpg", kill_group)
    monkeypatch.setattr(harness_engine, "_TERMINATE_GRACE_SECONDS", 0)
    request = {"cwd": str(tmp_path), "request_timeout_seconds": 0.01}
    if stop == "idle_timeout":
        request.update(request_timeout_seconds=30.0, idle_timeout_seconds=0.01)
    expected = PresentationCancelled if stop == "cancel" else PresentationGenerationError
    start = time.monotonic()
    with pytest.raises(expected, match=None if stop == "cancel" else "tool_timeout"):
        harness_engine._run_worker(request, {}, event, lambda _: None)
    assert time.monotonic() - start < _WAIT
    assert signals == [signal.SIGTERM, signal.SIGKILL]


def test_harness_progress_detects_changes_to_expected_svgs(tmp_path):
    svg_dir = tmp_path / "svg_output"
    svg_dir.mkdir()
    svg = svg_dir / "01_cover.svg"
    svg.write_text("<svg/>", encoding="utf-8")
    activity = HarnessPptEngine._progress(None, {svg.name, "02_content.svg"}, lambda: [tmp_path], report_activity=False)
    assert not activity("")
    (svg_dir / "unexpected.svg").touch()
    assert not activity("")
    (svg_dir / "02_content.svg").write_text("<svg/>", encoding="utf-8")
    assert activity("")
    assert not activity("")
    svg.write_text("<svg>正在绘制", encoding="utf-8")
    assert activity("")
    assert not activity("")


@pytest.mark.process_contract
@pytest.mark.parametrize("signal_type", ["heartbeat", "activity", "svg", "hard_timeout"])
def test_harness_runner_resets_idle_timeout_without_extending_hard_deadline(tmp_path, monkeypatch, signal_type):
    svg_dir = tmp_path / "svg_output"
    svg_dir.mkdir()
    svg = svg_dir / "01_cover.svg"
    script = """
import json
import sys
import time
from pathlib import Path

sys.stdin.readline()
signal_type, filename = sys.argv[1:]
for update in range(14):
    if signal_type == "svg":
        Path(filename).write_text("<svg/>" + " " * update, encoding="utf-8")
    elif signal_type == "activity":
        print(json.dumps({"type": "activity", "stage": "drawing", "message": "正在绘制"}), flush=True)
    else:
        print(json.dumps({"type": "heartbeat"}), flush=True)
    time.sleep(0.1)
print(json.dumps({"type": "done", "final_response": "完成"}), flush=True)
"""
    popen = subprocess.Popen

    def launch(_argv, **kwargs):
        return popen([sys.executable, "-B", "-c", script, signal_type, str(svg)], **kwargs)

    def stop(proc):
        # The fixture has no descendants. Avoid probing its process group in a sandbox.
        proc.terminate()
        proc.wait(timeout=_WAIT)

    monkeypatch.setattr(harness_engine.subprocess, "Popen", launch)
    monkeypatch.setattr(harness_engine, "_stop_worker", stop)
    progress = HarnessPptEngine._progress(None, {svg.name}, lambda: [tmp_path], report_activity=False)
    calls = []

    def activity(stage, message=""):
        calls.append((stage, message))
        return progress(stage, message)

    request = {
        "cwd": str(tmp_path), "request_timeout_seconds": 1.0 if signal_type == "hard_timeout" else _WAIT,
        "idle_timeout_seconds": 0.6,
    }
    if signal_type == "hard_timeout":
        with pytest.raises(PresentationGenerationError, match="tool_timeout"):
            harness_engine._run_worker(request, {}, threading.Event(), activity)
    else:
        assert harness_engine._run_worker(request, {}, threading.Event(), activity) == "完成"
    assert calls
    if signal_type != "activity":
        assert set(calls) == {("", "")}


class _Models:
    def __init__(self):
        self.section_started = threading.Event()
        self.block_sections = False
        self.repairs = []
        self.drawn_titles = []
        self.workloads = []
        self.images = []
        self.outline_pages = 1
        self.outline_prompt = ""
        self.outline_responses = []
        self.outline_options = []
        self.svg_responses = []
        self.svg_inputs = []
        self.svg_options = []

    def configured(self, workload):
        return workload in {"report_outline", "report_section"}

    def chat(self, workload):
        self.workloads.append(workload)
        return self

    def chat_json(self, messages, schema, *, cancel_event, bypass_cache, max_tokens=None, thinking_mode=None):
        assert model_interaction_is_private()
        assert bypass_cache
        data = json.loads(messages[-1]["content"])
        if '"slides"' in schema:
            assert data["question"]
            assert data["answer"]
            self.images = data["images"]
            self.outline_prompt = messages[0]["content"]
            self.outline_options.append((max_tokens, thinking_mode))
            if self.outline_responses:
                response = self.outline_responses.pop(0)
                if isinstance(response, Exception):
                    raise response
                return response
            return json.dumps({
                "title": "原大纲", "palette": {"foreground": "#112233"},
                "slides": [{"page_number": 1, "role": "cover", "title": "原封面", "speaker_notes": "原备注",
                            "image_refs": [image["filename"] for image in self.images]},
                           *[{"page_number": page, "title": f"第 {page} 页"}
                             for page in range(2, self.outline_pages + 1)]],
            })
        self.section_started.set()
        if self.block_sections:
            assert cancel_event.wait(_WAIT), "generation was never cancelled"
        slide = data["slide"]
        self.svg_inputs.append(data)
        self.svg_options.append((max_tokens, thinking_mode))
        self.drawn_titles.append(slide["title"])
        if "svg_to_repair" in data:
            self.repairs.append(data)
        if self.svg_responses:
            response = self.svg_responses.pop(0)
            if isinstance(response, Exception):
                raise response
            return response
        width, height = ("1024", "768") if "1024x768" in messages[0]["content"] else ("1280", "720")
        images = "".join(
            f'<image href="../images/{name}" x="60" y="80" width="64" height="48"/>'
            for name in slide["image_refs"]
        )
        return json.dumps({"svg": (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" lang="zh-CN"'
            f' data-pptx-page-role="{slide["role"]}">'
            f'<text x="60" y="70">{slide["title"]}</text>{images}</svg>'
        )})


class _Adapter(PptMasterAdapter):
    def __init__(self):
        super().__init__(None, "", 10)
        self.ready = True
        self.reject_first = False
        self.quality_errors = {}
        self.quality_error = None
        self.operations = []
        self.export_flags = []
        self.export_error = None
        self.notes = ""
        self.canvas_formats = {}
        self.compacted_pages = []

    def availability(self):
        return (True, "") if self.ready else (False, "ppt_master_scripts_missing")

    def init_workspace(self, workspace_dir, project_name, canvas_format, *, cancel_event=None):
        project = workspace_dir / project_name
        for name in ("svg_output", "images", "notes", "validation", "exports"):
            (project / name).mkdir(parents=True)
        self.canvas_formats[project] = canvas_format
        return project

    def calibrate_text(self, project_dir, roles, *, cancel_event=None):
        return "title: 36 px"

    def compact_svg_styles(self, project_dir, *, cancel_event=None):
        self.operations.append("compact")
        paths = sorted((project_dir / "svg_output").glob("*.svg"))
        self.compacted_pages.append([path.name for path in paths])
        for path in paths:
            path.write_bytes(path.read_bytes() + b"\n<!-- compacted -->")

    def stamp_native_fallbacks(self, project_dir, *, cancel_event=None):
        self.operations.append("stamp")

    def check_svg_quality(self, project_dir, *, cancel_event=None, native_charts_and_tables=False):
        self.operations.append("check")
        if self.quality_error:
            raise self.quality_error
        if self.quality_errors:
            return SvgQualityCheckResult(False, self.quality_errors, "failed")
        if self.reject_first:
            self.reject_first = False
            return SvgQualityCheckResult(False, {"01_cover.svg": [_OVERLAP_ERROR]}, "failed")
        return SvgQualityCheckResult(True, {}, "passed")

    def split_notes(self, project_dir, *, cancel_event=None):
        self.notes = (project_dir / "notes" / "total.md").read_text(encoding="utf-8")

    def finalize_svgs(self, project_dir, *, cancel_event=None):
        return project_dir / "svg_output"

    def export_pptx(self, project_dir, *, with_notes, native_charts_and_tables, cancel_event=None):
        self.operations.append("export")
        self.export_flags.append((with_notes, native_charts_and_tables))
        if self.export_error:
            raise self.export_error
        deck = Presentation()
        for svg in sorted((project_dir / "svg_output").glob("*.svg")):
            slide = deck.slides.add_slide(deck.slide_layouts[6])
            text = "".join(ET.parse(svg).getroot().itertext())
            slide.shapes.add_textbox(0, 0, 100, 100).text = text
            if not deck.core_properties.title:
                deck.core_properties.title = text
            note = project_dir / "notes" / svg.with_suffix(".md").name
            if with_notes and note.is_file():
                slide.notes_slide.notes_text_frame.text = note.read_text()
        path = project_dir / "exports" / "presentation.pptx"
        deck.save(str(path))
        return path


def _register(client, username):
    response = client.post("/api/auth/register", json={"username": username, "password": "pw123456"})
    assert response.status_code == 200, response.text
    data = response.json()
    return {"Authorization": f"Bearer {data['token']}"}, UserProfile.model_validate(data["user"])


@pytest.fixture
def world(monkeypatch, tmp_path, request):
    storage = tmp_path / "storage"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'presentations.db'}")
    monkeypatch.setenv("SILICON_NOTEBOOK_STORAGE_DIR", str(storage))
    monkeypatch.setenv("SILICON_NOTEBOOK_AUTH_OPTIONAL", "false")
    monkeypatch.setenv("PPT_MASTER_SKILL_DIR", "")
    if hasattr(request, "param"):
        monkeypatch.setenv("PPT_ALLOWED_GROUP_NAME", request.param)
    else:
        monkeypatch.delenv("PPT_ALLOWED_GROUP_NAME", raising=False)
    monkeypatch.setenv("PPT_MASTER_MAX_SLIDES", "18")
    monkeypatch.setenv("PPT_MASTER_PLAN_MAX_TOKENS", "30000")
    monkeypatch.setenv("PPT_MASTER_SVG_MAX_TOKENS", "31000")
    monkeypatch.setenv("EVENT_LOG_ENABLED", "false")
    monkeypatch.setenv("LLM_LOG_ENABLED", "false")
    get_settings.cache_clear()
    deps.repository.cache_clear()
    repo = deps.repository()
    runtime = repo._runtime
    assert runtime.pending_actions_service.presentations is runtime.presentations
    models, adapter = _Models(), _Adapter()
    runtime.presentations = PresentationJobs(
        settings=get_settings(), storage_dir=lambda: storage, models=models, source_files=runtime.source_files,
        ask_state=runtime.ask_state, sources=runtime.source_store,
        asset_reader=runtime.knowhow_store.get_notebook_asset, adapter=adapter,
        evidence_retriever=runtime.presentations._evidence_retriever,
    )
    runtime.pending_actions_service.presentations = runtime.presentations
    with TestClient(create_app()) as client:
        owner, owner_profile = _register(client, "a00788001")
        reader, reader_profile = _register(client, "b00788002")
        groups = runtime.groups
        access_group_id = None
        group_name = get_settings().ppt_allowed_group_name
        if group_name:
            access_group = groups.ensure_feature_group(
                setting_key=deps.PRESENTATION_ACCESS_GROUP_KEY, name=group_name,
            )
            assert access_group is not None
            access_group_id = access_group["id"]
            for profile in (owner_profile, reader_profile):
                groups.upsert_member(access_group_id, profile.id, role="member", added_by=access_group["owner_id"])
        notebook = client.post("/api/notebooks", headers=owner, json={"name": "Shared notebook"})
        assert notebook.status_code < 300, notebook.text
        notebook_id = notebook.json()["id"]
        runtime.sharing.add_member(notebook_id, reader_profile.id)
        answer = save_owned_answer(repo, notebook_id, owner_profile.id, "How does this work?")
        yield SimpleNamespace(
            client=client, owner=owner, owner_profile=owner_profile, reader=reader, reader_profile=reader_profile,
            notebook_id=notebook_id, answer=answer, storage=storage, repo=repo,
            models=models, adapter=adapter,
            access_group_id=access_group_id,
            base=f"/api/notebooks/{notebook_id}/presentations",
        )
    repo.close()
    deps.repository.cache_clear()
    get_settings.cache_clear()


def _start(world, **kwargs):
    result = world.client.post(
        world.base + "/from-answer", headers=world.owner, json={"answer_id": world.answer, **kwargs},
    )
    assert result.status_code == 202, result.text
    assert result.json()["status"] == "planning"
    return result.json()["id"]


def _get(world, job_id):
    response = world.client.get(f"{world.base}/{job_id}", headers=world.owner)
    assert response.status_code == 200, response.text
    return response.json()


def _await(world, job_id, status):
    return _until(lambda: _get(world, job_id), lambda job: job["status"] == status)


def _until(read, predicate):
    deadline = time.monotonic() + _WAIT
    while True:
        value = read()
        if predicate(value):
            return value
        assert time.monotonic() < deadline, value
        time.sleep(0.01)


def _directory(world, job_id):
    return world.storage / "presentations" / world.notebook_id / job_id


def _bridge_cli(env, *args, expected=0):
    result = subprocess.run(
        [sys.executable, "-B", "-m", "app.services.presentations.notebook_bridge_cli", *args],
        env=env, capture_output=True, text=True, timeout=_WAIT,
    )
    assert result.returncode == expected, result.stdout
    assert not result.stderr
    return json.loads(result.stdout)


def _bridge_evidence(text="尚缺实验参数"):
    item = AskEvidenceItem(
        key="k1", kind="chunk", text=text,
        anchor=AnswerAnchor(
            key="k1", object_id="", object_type="", label="实验", source_id="source",
            element_id="element", source_file_name="实验.pdf", location_label="第 2 页",
        ),
    )
    foreign = item.model_copy(update={"anchor": item.anchor.model_copy(update={"notebook_id": "another"})})
    return AskEvidence(mode="chunk", evidence_kind="retrieval", items=[item, foreign])


def _bridge_image(tmp_path, notebook_id, asset_id="asset"):
    path = tmp_path / "assets" / notebook_id / f"{asset_id}.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (20, 12)).save(path)
    return path, {"id": asset_id, "notebook_id": notebook_id, "source_id": "source", "mime": "image/png"}


def _bridge_image_sources():
    return SimpleNamespace(image_asset_rows=lambda ids: [
        (element_id, json.dumps({"asset_id": "asset", "caption": "实验原图"})) for element_id in ids
    ])


@pytest.mark.parametrize("phase", ["plan", "generate", "revise", "framework"])
def test_disabled_harness_retrieval_skips_bridge_and_worker_credentials(harness_presentation, monkeypatch, phase):
    job = harness_presentation
    config = job.config.model_copy(update={"notebook_retrieval_enabled": False})

    def unexpected_bridge(*_args, **_kwargs):
        pytest.fail("Disabled retrieval must not construct the bridge")

    monkeypatch.setattr(harness_engine, "NotebookRetrievalBridge", unexpected_bridge)
    monkeypatch.setenv("PPT_NOTEBOOK_BRIDGE_SOCKET", "parent-socket")
    monkeypatch.setenv("PPT_NOTEBOOK_BRIDGE_TOKEN", "parent-token")

    slide = job.outline.slides[0]
    updated_slide = slide.model_copy(update={"title": "更新后的封面"})
    updated_outline = job.outline.model_copy(update={"slides": [updated_slide, *job.outline.slides[1:]]})
    calls = []

    def run(request, env, _event, _activity):
        calls.append(request["prompt"])
        assert "PPT_NOTEBOOK_BRIDGE_SOCKET" not in env
        assert "PPT_NOTEBOOK_BRIDGE_TOKEN" not in env
        cwd = Path(request["cwd"])
        brief = (cwd / f"{phase}_brief.md").read_text()
        assert "notebook_bridge_cli" not in brief
        if phase in {"plan", "generate"}:
            assert "仅使用本次提供的 source_materials.json，不要额外检索当前笔记本。" in brief
        else:
            assert "仅使用本次提供的素材，不要额外检索当前笔记本。" in brief
            assert "source_materials.json" not in brief
        if phase == "plan":
            return job.outline.model_dump_json()
        if phase == "generate":
            _harness_project(job)
        if phase == "framework":
            (cwd / "svg_output" / slide_name(updated_slide)).write_text(_harness_svg(updated_slide))
        return "完成"

    engine = job.engine(run, unexpected_bridge)
    if phase == "plan":
        engine.plan(job.workspace, "current", job.source, config, job.event, user_id="user")
    elif phase == "generate":
        engine.generate(
            job.workspace, job.source, config, job.outline, job.event, lambda *_args, **_kwargs: None,
            notebook_id="current", user_id="user",
        )
    elif phase == "revise":
        project = _harness_project(job)
        engine.revise_slide(
            project, slide=slide, config=config, outline=job.outline, source_materials=job.source,
            current_svg=_harness_svg(slide), instruction="补充细节", extra_evidence=[], event=job.event,
            notebook_id="current", user_id="user",
        )
    else:
        engine.update_framework(
            _harness_project(job), old_config=config, new_config=config,
            old_outline=job.outline, new_outline=updated_outline, source=job.source,
            extra_evidence_by_slide={}, event=job.event, progress=lambda *_args: None,
            notebook_id="current", user_id="user",
        )
    assert len(calls) == 1


@pytest.mark.process_contract
@pytest.mark.parametrize(("level", "searches", "images"), [("light", 4, 6), ("deep", 18, 18)])
def test_harness_plan_enforces_catalog_retrieval_budget(harness_presentation, level, searches, images):
    job = harness_presentation
    config = job.config.model_copy(update={"notebook_retrieval_level": level})
    storage = job.workspace.parent
    _, image_row = _bridge_image(storage, "current")

    def run(_request, env, _event, _activity):
        brief = (job.workspace / "plan_brief.md").read_text()
        assert f"最多 {searches} 次检索、最多 {images} 张原图" in brief
        for remaining in reversed(range(searches)):
            result = _bridge_cli(env, "search", "--query", "实验")
            assert result["remaining_searches"] == remaining
        assert _bridge_cli(env, "search", "--query", "实验", expected=1)["error"] == "search_budget_exceeded"
        for remaining in reversed(range(images)):
            result = _bridge_cli(env, "fetch-image", "--asset-id", "asset")
            assert result["remaining_images"] == remaining
        assert _bridge_cli(env, "fetch-image", "--asset-id", "asset", expected=1)["error"] == "image_budget_exceeded"
        return job.outline.model_dump_json()

    engine = HarnessPptEngine(
        settings=job.settings, models=SimpleNamespace(registry=job.registry), adapter=job.adapter,
        source_files=SimpleNamespace(storage_dir=storage), sources=_bridge_image_sources(),
        asset_reader={"asset": image_row}.get, runner=run, evidence_retriever=lambda *_args, **_kw: _bridge_evidence(),
    )
    assert engine.plan(job.workspace, "current", job.source, config, job.event, user_id="user").slides


@pytest.mark.process_contract
def test_notebook_bridge_cli_search_and_image_fetch(tmp_path):
    notebook_id = "current"
    cancel = threading.Event()
    image, local = _bridge_image(tmp_path, notebook_id)
    _, foreign = _bridge_image(tmp_path, "another", "foreign")
    escape = image.with_name("escape.png")
    escape.symlink_to(tmp_path / "assets" / "another" / "foreign.png")
    malformed = image.with_name("malformed.png")
    malformed.write_text("not a PNG")
    rows = {row["id"]: row for row in (
        local, foreign, {**local, "id": "escape"}, {**local, "id": "malformed"},
        {**local, "id": "unbound", "source_id": ""},
    )}
    activity = []
    work = tmp_path / "workspace"
    project = work / "presentation_created" / "images"
    project.mkdir(parents=True)
    images = work / "images"
    images.mkdir()
    (images / "image_1.png").write_bytes(image.read_bytes())

    def retrieve(notebook, query, *, user_id, cancel_event):
        assert (notebook, query, user_id, cancel_event) == (notebook_id, "检索词", "user", cancel)
        assert model_interaction_is_private()
        return _bridge_evidence()

    with NotebookRetrievalBridge(
        notebook_id=notebook_id, user_id="user", workspace_images_dir=images,
        evidence_retriever=retrieve, sources=_bridge_image_sources(),
        source_files=SimpleNamespace(storage_dir=tmp_path), asset_reader=rows.get,
        cancel_event=cancel, on_activity=activity.append,
    ) as bridge:
        env = {
            "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
            "PPT_NOTEBOOK_BRIDGE_SOCKET": str(bridge.socket_path),
            "PPT_NOTEBOOK_BRIDGE_TOKEN": bridge.token,
        }
        assert stat.S_IMODE(bridge.socket_path.stat().st_mode) == 0o600
        assert stat.S_IMODE(bridge.socket_path.parent.stat().st_mode) == 0o700
        assert _bridge_cli(
            {**env, "PPT_NOTEBOOK_BRIDGE_TOKEN": "wrong"}, "search", "--query", "检索词", expected=1,
        ) == {"ok": False, "error": "unauthorized"}
        assert _bridge_cli(env, "search", "--query", "图" * (MAX_QUERY_CHARS + 1), expected=1)[
            "error"
        ] == "query_too_long"
        for index in range(MAX_NOTEBOOK_SEARCHES_PER_RUN):
            result = _bridge_cli(env, "search", "--query", "检索词")
            assert result == {"ok": True, "remaining_searches": MAX_NOTEBOOK_SEARCHES_PER_RUN - index - 1,
                              "items": [{"label": "实验", "source_file_name": "实验.pdf", "location_label": "第 2 页",
                                         "quoted_span": "尚缺实验参数", "images": [
                                             {"asset_id": "asset", "caption": "实验原图"},
                                         ]}]}
        assert _bridge_cli(env, "search", "--query", "检索词", expected=1)["error"] == "search_budget_exceeded"
        assert len(bridge.retrieved_citations) == 1
        assert activity == ["正在检索当前笔记本补充资料"] * MAX_NOTEBOOK_SEARCHES_PER_RUN
        rejected = {"foreign": "image_not_found", "escape": "image_not_found",
                    "unbound": "image_not_found", "malformed": "invalid_image"}
        for name, error in rejected.items():
            assert _bridge_cli(env, "fetch-image", "--asset-id", name, expected=1)["error"] == error
        for _ in range(MAX_NOTEBOOK_IMAGE_FETCHES_PER_RUN - len(rejected)):
            result = _bridge_cli(env, "fetch-image", "--asset-id", "asset")
            assert (result["svg_href"], result["width"], result["height"]) == ("../images/image_2.png", 20, 12)
        assert result["remaining_images"] == 0
        assert _bridge_cli(env, "fetch-image", "--asset-id", "asset", expected=1)["error"] == "image_budget_exceeded"
        assert (images / "image_2.png").read_bytes() == image.read_bytes()
        assert (project / "image_2.png").read_bytes() == image.read_bytes()
        assert len(bridge.fetched_images) == 1
        assert activity.count("正在获取当前笔记本原图") == MAX_NOTEBOOK_IMAGE_FETCHES_PER_RUN
    assert not bridge.socket_path.parent.exists()


@pytest.mark.process_contract
@pytest.mark.parametrize("revoke_during", ["before_requests", "asset_lookup", "search_permission"])
def test_background_presentation_rechecks_notebook_read_access(
    world, harness_presentation, monkeypatch, revoke_during,
):
    runtime = world.repo._runtime
    jobs = runtime.presentations
    job = harness_presentation
    reader_id = world.reader_profile.id
    answer_id = save_owned_answer(world.repo, world.notebook_id, reader_id, "What did I learn?")
    started, resume, checked = (threading.Event() for _ in range(3))
    results = []
    image_reads = []
    _, image = _bridge_image(world.storage, world.notebook_id)

    def revoke_access():
        runtime.sharing.remove_member(world.notebook_id, reader_id)

    def read_asset(asset_id):
        image_reads.append(asset_id)
        if revoke_during == "asset_lookup":
            revoke_access()
        return image

    def can_read(notebook_id, user_id):
        allowed = runtime.sharing_store.user_can_read_notebook(notebook_id, user_id)
        if allowed and revoke_during == "search_permission":
            revoke_access()
        return allowed

    def ask_evidence(_notebook, request, **kwargs):
        assert model_interaction_is_private()
        assert (request.question, request.mode) == ("检索词", "chunk")
        return _bridge_evidence()

    monkeypatch.setattr(runtime, "ask_service", lambda: SimpleNamespace(ask_evidence=ask_evidence))
    assert jobs._evidence_retriever(world.notebook_id, "检索词", user_id=reader_id, cancel_event=job.event).items

    def run(_request, env, _event, _activity):
        started.set()
        assert resume.wait(_WAIT)
        actions = [("search", "--query", "检索词"), ("fetch-image", "--asset-id", "asset")]
        if revoke_during == "asset_lookup":
            actions.reverse()
        results.extend(_bridge_cli(env, *action, expected=1) for action in actions)
        checked.set()
        return job.outline.model_dump_json()

    engine = HarnessPptEngine(
        settings=job.settings, models=SimpleNamespace(registry=job.registry), adapter=job.adapter,
        source_files=runtime.source_files, sources=_bridge_image_sources(), asset_reader=read_asset,
        runner=run, evidence_retriever=jobs._evidence_retriever, can_read_notebook=can_read,
    )
    monkeypatch.setattr(jobs, "_engine", engine)
    monkeypatch.setattr(runtime, "ask_service", pytest.fail)
    monkeypatch.setattr("app.services.presentations.jobs.harness_sdk_available", lambda: True)
    response = world.client.post(world.base + "/from-answer", headers=world.reader, json={"answer_id": answer_id})
    try:
        assert response.status_code == 202, response.text
        assert started.wait(_WAIT)
        if revoke_during == "before_requests":
            revoke_access()
    finally:
        resume.set()
    assert checked.wait(_WAIT)
    assert results == [{"ok": False, "error": "access_denied"}] * 2
    assert image_reads == (["asset"] if revoke_during == "asset_lookup" else [])
    with pytest.raises(PresentationGenerationError, match="access_denied"):
        jobs._evidence_retriever(world.notebook_id, "检索词", user_id=reader_id, cancel_event=job.event)
    job_id = response.json()["id"]
    _until(lambda: jobs.get(world.notebook_id, job_id, reader_id), lambda detail: detail.status == "outline_ready")
    images = _directory(world, job_id) / "workspace" / "images"
    assert not list(images.iterdir())


@pytest.mark.process_contract
def test_harness_notebook_materials_preview_and_framework_reuse(world, harness_presentation, monkeypatch):
    jobs = world.repo._runtime.presentations
    job = harness_presentation
    _, image_row = _bridge_image(world.storage, world.notebook_id)
    generated = threading.Event()
    resume = threading.Event()
    sockets = []

    def retrieve(notebook, query, *, user_id, cancel_event):
        assert (notebook, user_id) == (world.notebook_id, world.owner_profile.id)
        assert not cancel_event.is_set() and model_interaction_is_private()
        return _bridge_evidence("模型使用的原文")

    def run(request, env, _event, activity):
        workspace = Path(request["cwd"])
        sockets.append(Path(env["PPT_NOTEBOOK_BRIDGE_SOCKET"]))
        assert "DATABASE_URL" not in env and "JWT_SECRET" not in env
        assert not any(secret in json.dumps(request) for secret in (env["PPT_NOTEBOOK_BRIDGE_TOKEN"], _TEST_HARNESS_KEY))
        if (workspace / "plan_brief.md").exists() and not (workspace / "generate_brief.md").exists():
            assert "notebook_bridge_cli" in (workspace / "plan_brief.md").read_text()
            _bridge_cli(env, "search", "--query", "私有检索词")
            planned_image = _bridge_cli(env, "fetch-image", "--asset-id", "asset")
            first, second = job.outline.slides
            first = first.model_copy(update={"image_refs": [planned_image["filename"]]})
            return job.outline.model_copy(update={"slides": [first, second]}).model_dump_json()
        if (workspace / "revise_brief.md").exists():
            assert "notebook_bridge_cli" in (workspace / "revise_brief.md").read_text()
            _bridge_cli(env, "search", "--query", "私有检索词")
            return "完成"
        if (workspace / "framework_brief.md").exists():
            assert "notebook_bridge_cli" in (workspace / "framework_brief.md").read_text()
            _bridge_cli(env, "search", "--query", "私有检索词")
            new_image = _bridge_cli(env, "fetch-image", "--asset-id", "asset")
            new_slide = job.outline.slides[1].model_copy(update={"title": "新内容"})
            (workspace / "svg_output" / slide_name(new_slide)).write_text(
                _harness_svg(new_slide, f'<image href="{new_image["svg_href"]}" width="20" height="12" />'),
            )
            return "完成"
        assert "notebook_bridge_cli" in (workspace / "generate_brief.md").read_text()
        source = json.loads((workspace / "source_materials.json").read_bytes())
        assert any(citation["quoted_span"] == "模型使用的原文" for citation in source["citations"])
        planned_image, = source["images"]
        result = _bridge_cli(env, "search", "--query", "私有检索词")
        image = _bridge_cli(env, "fetch-image", "--asset-id", result["items"][0]["images"][0]["asset_id"])
        # Fetch before project creation, so the backend must mirror it before publishing.
        generation = SimpleNamespace(workspace=workspace, config=job.config, outline=job.outline, adapter=job.adapter)
        contents = (
            f'<image href="../images/{planned_image["filename"]}" width="20" height="12" />'
            f'<image href="{image["svg_href"]}" width="20" height="12" />'
        )
        project = _harness_project(generation, contents=contents)
        job.adapter.export_pptx(project, with_notes=False, native_charts_and_tables=True)
        activity("drawing")
        generated.set()
        assert resume.wait(_WAIT)
        return "完成"

    engine = HarnessPptEngine(
        settings=job.settings, models=SimpleNamespace(registry=job.registry), adapter=job.adapter,
        source_files=SimpleNamespace(storage_dir=world.storage), sources=_bridge_image_sources(),
        asset_reader={"asset": image_row}.get, runner=run, evidence_retriever=retrieve,
    )
    monkeypatch.setattr(jobs, "_engine", engine)
    monkeypatch.setattr("app.services.presentations.jobs.harness_sdk_available", lambda: True)
    catalog = world.client.get("/api/presentations/catalog", headers=world.owner).json()
    assert catalog["supports_notebook_retrieval"] is True
    job_id = _start(world, generation_flow="direct", with_notes=False)
    url = f"{world.base}/{job_id}"
    try:
        assert generated.wait(_WAIT)
        active = _get(world, job_id)
        assert active["slides"][0]["has_preview"]
        assert {"正在检索当前笔记本补充资料", "正在获取当前笔记本原图"} <= {
            entry["message"] for entry in active["activity_log"]
        }
        assert "私有检索词" not in json.dumps(active["activity_log"], ensure_ascii=False)
        preview = world.client.get(url + "/slides/1/preview", headers=world.owner)
        assert "data:image/png;base64," in preview.text
    finally:
        resume.set()
    done = _await(world, job_id, "done")
    assert done["source_materials"]["image_count"] == 2
    assert job.adapter.operations.count("export") == 2
    assert [citation["quoted_span"] for citation in done["source_materials"]["citations"]].count("模型使用的原文") == 1
    assert [slide["image_refs"] for slide in done["outline"]["slides"]] == [["image_1.png"], []]
    before = world.client.get(url + "/slides/1/preview", headers=world.owner).content

    revised = world.client.post(url + "/slides/1/revise", headers=world.owner, json={"instruction": "保留原图"})
    assert revised.status_code == 202, revised.text
    done = _await(world, job_id, "done")
    assert not done["revision_notice"] and done["slides"][0]["can_revert"]

    edited = {**done["outline"], "title": "只改标题"}
    result = world.client.post(url + "/framework", headers=world.owner, json=edited)
    assert result.status_code == 202, result.text
    done = _await(world, job_id, "done")
    assert done["title"] == "只改标题" and not done["revision_notice"]
    assert world.client.get(url + "/slides/1/preview", headers=world.owner).content == before

    edited["slides"][1]["title"] = "新内容"
    result = world.client.post(url + "/framework", headers=world.owner, json=edited)
    assert result.status_code == 202, result.text
    done = _await(world, job_id, "done")
    assert not done["revision_notice"] and done["source_materials"]["image_count"] == 3
    assert [slide["image_refs"] for slide in done["outline"]["slides"]] == [["image_1.png"], []]
    assert "data:image/png;base64," in world.client.get(url + "/slides/2/preview", headers=world.owner).text
    assert len(sockets) == 4 and not any(path.exists() for path in sockets)


@pytest.mark.parametrize(("engine_kind", "unfinished_svg"), [
    ("legacy", None),
    ("harness", '<svg xmlns="http://www.w3.org/2000/svg"><script /></svg>'),
    ("harness", '<svg xmlns="http://www.w3.org/2000/svg"><text'),
])
def test_serves_valid_slide_during_generation(world, harness_presentation, monkeypatch, engine_kind, unfinished_svg):
    world.models.outline_pages = 2
    waiting_on_second = threading.Event()
    finish_second = threading.Event()
    jobs = world.repo._runtime.presentations
    if engine_kind == "harness":
        def run(request, _env, _event, activity):
            workspace = Path(request["cwd"])
            outline = PresentationOutline.model_validate_json((workspace / "outline.json").read_bytes())
            project = world.adapter.init_workspace(workspace, "presentation", "ppt169")
            first, second = outline.slides
            first_path = project / "svg_output" / slide_name(first)
            first_path.write_text(_harness_svg(first), encoding="utf-8")
            activity("drawing")
            second_path = project / "svg_output" / slide_name(second)
            second_path.write_text(unfinished_svg, encoding="utf-8")
            activity("drawing")
            activity("")
            waiting_on_second.set()
            assert finish_second.wait(_WAIT)
            second_path.write_text(_harness_svg(second), encoding="utf-8")
            activity("drawing")
            return "完成"

        engine = harness_presentation.engine(run)
        monkeypatch.setattr(engine, "plan", jobs._engine.plan)
        monkeypatch.setattr(jobs, "_engine", engine)
    else:
        draw = jobs._engine._draw

        def wait_on_second(path, slide, config, system, data, event):
            if slide.page_number == 2:
                waiting_on_second.set()
                assert finish_second.wait(_WAIT)
            draw(path, slide, config, system, data, event)

        monkeypatch.setattr(jobs._engine, "_draw", wait_on_second)

    job_id = _start(world, generation_flow="direct", with_notes=False)
    url = f"{world.base}/{job_id}"
    try:
        assert waiting_on_second.wait(_WAIT)
        running = _get(world, job_id)
        assert running["status"] == "generating"
        assert not running["download_ready"]
        first, second = running["slides"]
        assert first["has_preview"] and first["revision"] == 0
        assert not second["has_preview"]
        preview = world.client.get(url + "/slides/1/preview", headers=world.owner)
        assert preview.status_code == 200
        assert preview.headers["content-type"] == "image/svg+xml"
        assert "img-src data:" in preview.headers["content-security-policy"]
        root = ET.fromstring(preview.content)
        assert root.attrib["data-pptx-page-role"] == "cover"
        assert "原封面" in "".join(root.itertext())
        assert world.client.get(url + "/slides/2/preview", headers=world.owner).status_code == 404
        assert world.client.get(url + "/download", headers=world.owner).status_code == 404
    finally:
        finish_second.set()
    done = _await(world, job_id, "done")
    assert all(slide["has_preview"] for slide in done["slides"])
    final_preview = world.client.get(url + "/slides/1/preview", headers=world.owner)
    assert final_preview.status_code == 200
    assert done["slides"][0]["revision"] == first["revision"] + (final_preview.content != preview.content)


def test_pending_actions_publishes_persisted_presentation_states(world, monkeypatch):
    runtime = world.repo._runtime
    user_id = world.owner_profile.id
    pending = runtime.pending_actions_service
    workers = []
    snapshots = []

    def queue(fn, *args, name):
        assert name == "presentation_generation"
        workers.append(lambda: fn(*args))

    def publish(actor_id):
        assert actor_id == user_id
        assert not runtime.presentations._lock.locked()
        snapshots.append(pending.list_for_user(actor_id))

    monkeypatch.setattr(background_jobs, "submit", queue)
    monkeypatch.setattr(pending_bus, "mark_dirty", publish)
    job_id = _start(world, generation_flow="outline_first")
    assert snapshots[-1] == {"count": 0, "items": [{
        "type": "presentation",
        "presentation_id": job_id,
        "notebook_id": world.notebook_id,
        "notebook_name": "Shared notebook",
        "answer_id": world.answer,
        "title": "演示文稿",
        "state": "planning",
        "stage": "planning",
        "progress": {"done": 0, "total": 0},
        "user_message": "",
    }]}

    workers.pop(0)()
    assert snapshots[-1]["count"] == 1 and snapshots[-1]["items"][0]["state"] == "outline_ready"
    outline = _get(world, job_id)["outline"]
    response = world.client.post(
        f"{world.base}/{job_id}/confirm-outline", headers=world.owner,
        json={field: outline[field] for field in ("title", "subtitle", "slides")},
    )
    assert response.status_code == 202, response.text
    assert snapshots[-1]["count"] == 0 and snapshots[-1]["items"][0]["state"] == "generating"
    workers.pop(0)()
    assert any(
        snapshot["count"] == 0 and item["state"] == "generating" and item["progress"] == {"done": 1, "total": 1}
        for snapshot in snapshots for item in snapshot["items"]
    )
    assert snapshots[-1]["count"] == 1 and snapshots[-1]["items"][0]["state"] == "done"

    world.models.outline_responses = ["invalid outline"] * 2
    failed_id = _start(world)
    workers.pop(0)()
    assert snapshots[-1]["count"] == 2
    failed, done = snapshots[-1]["items"]
    assert (failed["presentation_id"], failed["state"]) == (failed_id, "failed")
    assert failed["user_message"] == _get(world, failed_id)["user_message"] != ""
    assert (done["presentation_id"], done["state"], done["user_message"]) == (job_id, "done", "")

    draft_id = _start(world)
    workers.pop(0)()
    assert snapshots[-1]["count"] == 3
    assert world.client.post(f"{world.base}/{draft_id}/cancel", headers=world.owner).status_code == 200
    assert snapshots[-1]["count"] == 2
    assert draft_id not in {item["presentation_id"] for item in snapshots[-1]["items"]}
    assert world.client.delete(f"{world.base}/{job_id}", headers=world.owner).status_code == 204
    assert snapshots[-1]["count"] == 1 and snapshots[-1]["items"] == [failed]
    assert pending.list_for_user(world.reader_profile.id) == {"count": 0, "items": []}
    assert runtime.groups.remove_member(world.access_group_id, user_id)
    assert pending.list_for_user(user_id) == {"count": 0, "items": []}


def test_presentation_access_requires_membership_in_the_seeded_group(world):
    groups = world.repo._runtime.groups
    group_id = world.access_group_id
    setting_key = deps.PRESENTATION_ACCESS_GROUP_KEY
    group = groups.get_group(group_id)
    assert group["name"] == "演示文稿权限组"
    assert group["kind"] == "domain" and not group["is_public"]
    assert groups.user_group_role(group_id, group["owner_id"]) == "admin"
    assert groups.ensure_feature_group(setting_key=setting_key, name="不会覆盖现有名称") == group
    actor_id = world.reader_profile.id
    assert groups.remove_member(group_id, actor_id)
    catalog_url = "/api/presentations/catalog"
    assert world.client.get(catalog_url).status_code == 401
    catalog = world.client.get(catalog_url, headers=world.reader).json()
    assert (catalog["permitted"], catalog["available"]) == (False, False)
    assert catalog["unavailable_reason"] == "presentation_permission_required"

    job = f"{world.base}/unused"
    for method, url in (
        ("GET", world.base), ("POST", f"{world.base}/from-answer"), ("GET", job),
        ("GET", f"{job}/download"), ("GET", f"{job}/slides/1/preview"),
        ("POST", f"{job}/slides/1/revise"), ("POST", f"{job}/slides/1/revert"),
        ("POST", f"{job}/framework"), ("POST", f"{job}/confirm-outline"),
        ("POST", f"{job}/cancel"), ("DELETE", job),
    ):
        response = world.client.request(method, url, headers=world.reader, json={"answer_id": world.answer})
        assert response.status_code == 403, (method, url, response.text)
        assert "请联系管理员将你加入演示文稿权限组" in response.text

    spoof = world.client.post("/api/groups", headers=world.reader, json={
        "name": group["name"], "kind": "project",
    })
    assert spoof.status_code == 200, spoof.text
    assert world.client.get(world.base, headers=world.reader).status_code == 403

    assert groups.upsert_member(group_id, actor_id, role="member", added_by=group["owner_id"]) == "added"
    assert world.client.get(catalog_url, headers=world.reader).json()["permitted"] is True
    assert world.client.get(world.base, headers=world.reader).status_code == 200
    assert groups.update_group(group_id, name="更名后的演示文稿权限组")
    assert world.client.get(world.base, headers=world.reader).status_code == 200
    assert groups.delete_group(group_id)
    assert groups.get_feature_group_id(setting_key) == group_id
    assert groups.ensure_feature_group(setting_key=setting_key, name=group["name"]) is None
    assert world.client.get(world.base, headers=world.reader).status_code == 403


@pytest.mark.parametrize("world", [""], indirect=True)
def test_presentation_access_gate_can_be_disabled(world):
    assert world.access_group_id is None
    response = world.client.get("/api/presentations/catalog", headers=world.reader)
    assert response.status_code == 200 and response.json()["permitted"] is True
    assert world.client.get(world.base, headers=world.reader).status_code == 200


def test_pending_actions_requires_current_read_access_and_bounds_recent_results(world):
    runtime = world.repo._runtime
    pending = runtime.pending_actions_service
    reader_id = world.reader_profile.id
    answer_id = save_owned_answer(world.repo, world.notebook_id, reader_id, "What did I learn?")
    response = world.client.post(world.base + "/from-answer", headers=world.reader, json={"answer_id": answer_id})
    assert response.status_code == 202, response.text
    job_id = response.json()["id"]
    url = f"{world.base}/{job_id}"

    def read():
        return world.client.get(url, headers=world.reader).json()

    _until(read, lambda job: job["status"] == "outline_ready")
    reader_items = pending.list_for_user(reader_id)
    assert reader_items["count"] == 1
    assert [item["presentation_id"] for item in reader_items["items"]] == [job_id]
    assert reader_items["items"][0]["notebook_name"] == "Shared notebook"
    assert pending.list_for_user(world.owner_profile.id) == {"count": 0, "items": []}

    original = json.loads((_directory(world, job_id) / "meta.json").read_text(encoding="utf-8"))
    now = datetime.now(timezone.utc)
    for index in range(21):
        item_id = f"recent-{index}"
        directory = _directory(world, item_id)
        directory.mkdir()
        meta = {**original, "id": item_id, "status": "done", "stage": "done",
                "updated_at": (now - timedelta(minutes=index)).isoformat()}
        (directory / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    reader_items = pending.list_for_user(reader_id)
    assert reader_items["count"] == 20
    assert [item["presentation_id"] for item in reader_items["items"]] == ["recent-0", job_id, *(
        f"recent-{index}" for index in range(1, 19)
    )]

    for index in range(21):
        path = _directory(world, f"recent-{index}") / "meta.json"
        meta = json.loads(path.read_text(encoding="utf-8"))
        meta["updated_at"] = (now - timedelta(hours=25)).isoformat()
        path.write_text(json.dumps(meta), encoding="utf-8")
    assert pending.list_for_user(reader_id)["items"] == [reader_items["items"][1]]
    runtime.sharing.remove_member(world.notebook_id, reader_id)
    assert world.client.get(url, headers=world.reader).status_code == 404
    assert pending.list_for_user(reader_id) == {"count": 0, "items": []}


@pytest.mark.parametrize("response", [MalformedModelResponse(reason="invalid_json"), "{", '{"slides":[]}'])
def test_outline_recovers_from_format_failure_without_thinking(world, tmp_path, response):
    world.models.outline_responses = [response]
    world.adapter.skill_dir = tmp_path
    references = tmp_path / "references"
    (references / "visual-styles").mkdir(parents=True)
    (references / "modes").mkdir()
    (references / "visual-styles" / "blueprint.md").write_text("蓝图规划说明" * 400 + "风格长文结尾", encoding="utf-8")
    (references / "modes" / "instructional.md").write_text("教学规划说明", encoding="utf-8")
    (references / "shared-standards-core.md").write_text("绘制规范标记", encoding="utf-8")
    (references / "semantic-svg.md").write_text("图形语义标记", encoding="utf-8")

    planned = _await(world, _start(world), "outline_ready")
    assert planned["outline"]["title"] == "原大纲"
    assert world.models.outline_options == [(30000, None), (30000, "disabled")]
    for expected in ("蓝图规划说明", "教学规划说明", "80–150 字"):
        assert expected in world.models.outline_prompt
    for excluded in ("风格长文结尾", "绘制规范标记", "图形语义标记"):
        assert excluded not in world.models.outline_prompt


@pytest.mark.parametrize(("responses", "code", "reason"), [
    ([MalformedModelResponse(reason="invalid_json"), "{"], "outline_json_failed", "关闭演讲备注后重试"),
    ([ModelProviderError("private model detail")] * 2, "outline_model_failed", "确认模型服务正常后重试"),
])
def test_outline_failure_reports_actionable_reason(world, responses, code, reason):
    world.models.outline_responses = responses.copy()
    failed = _await(world, _start(world), "failed")
    assert failed["error_code"] == code
    assert reason in failed["user_message"]
    assert "private model detail" not in failed["user_message"]
    assert world.models.outline_options == [(30000, None), (30000, "disabled")]


def test_target_pages_prompt_limit_and_legacy_job(world):
    world.models.outline_pages = 6
    job_id = _start(world, target_pages=5, page_range="detailed")
    result = _await(world, job_id, "outline_ready")
    assert result["style_config"]["target_pages"] == 5
    assert result["total_pages"] == len(result["outline"]["slides"]) == 5
    assert "请严格规划恰好 5 页演示文稿（包含封面页与结束页）" in world.models.outline_prompt
    assert "逐步展开材料支持的细节和论证" not in world.models.outline_prompt
    deployment_max = get_settings().ppt_master_max_slides
    assert deployment_max < 30
    for invalid in (2, deployment_max + 1, 31, 4.5):
        response = world.client.post(world.base + "/from-answer", headers=world.owner, json={
            "answer_id": world.answer, "target_pages": invalid,
        })
        assert response.status_code == 422, response.text
    meta_path = _directory(world, job_id) / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    del meta["style_config"]["target_pages"]
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    assert _get(world, job_id)["style_config"]["target_pages"] is None


def test_svg_comments_and_root_attributes_are_normalized():
    slide = PresentationSlideOutline(page_number=1, role="cover", title="封面")
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 5 4" lang="en">'
        '<!-- comment --><text>公式</text></svg>'
    )
    root = ET.fromstring(_normalize_and_validate_svg(svg, slide, "ppt169", set()))
    assert root.attrib == {"viewBox": "0 0 1280 720", "lang": "zh-CN", "data-pptx-page-role": "cover"}
    assert root[0].text == "公式"


def test_svg_normalizes_only_direct_decorative_groups():
    slide = PresentationSlideOutline(page_number=1, role="cover", title="封面")
    svg = """
    <svg xmlns="http://www.w3.org/2000/svg">
      <g id="grid" data-pptx-bounds="0 0 1280 720"><line /></g>
      <g id="gridlines"><line /></g>
      <g id="FRAME_thin"><rect /></g>
      <g id="panel-background"><rect /></g>
      <g id="large" data-pptx-bounds="0 0 960 720"><rect /></g>
      <g data-pptx-bounds="0 0 1280 720"><rect /></g>
      <g id="header-grid" data-pptx-bounds="0 0 1280 720"><g><text>标题</text></g></g>
      <g id="photo-bg" data-pptx-bounds="0 0 1280 720"><image href="../images/a.png" /></g>
      <g id="chart-grid" data-pptx-bounds="0 0 1280 720" data-pptx-replace-with="chart"><rect /></g>
      <g id="gridlineage" data-pptx-bounds="0 0 900 720"><g id="bg" /></g>
    </svg>
    """
    root = ET.fromstring(_normalize_and_validate_svg(svg, slide, "ppt169", {"../images/a.png"}))
    originals = {group.get("id"): group for group in ET.fromstring(svg) if group.get("id")}
    decorations = {"grid", "gridlines", "FRAME_thin", "panel-background", "large", "layer-1"}
    assert {group.get("id") for group in root if group.get("data-pptx-role") == "decoration"} == decorations
    for group in root:
        gid = group.get("id")
        assert gid
        if gid in decorations:
            assert group.get("data-pptx-bounds")
            if gid == "large":
                assert group.get("data-pptx-bounds") == "0 0 960 720"
            elif gid in {"gridlines", "FRAME_thin", "panel-background"}:
                assert group.get("data-pptx-bounds") == "0 0 1280 720"
        else:
            assert ET.tostring(group) == ET.tostring(originals[gid])


def test_repair_hints_cover_common_quality_errors_without_duplicates():
    errors = [
        "Sibling content groups OVERLAP",
        "两组重叠",
        "Missing data-pptx-bounds",
        "Incorrect data-pptx-role for decoration",
        "Text exceeds margin",
        "Text outside expected region",
        "Invalid native metadata for semantic-table",
    ]
    hints = _repair_hints(errors)
    assert len(hints) == 5
    assert any("互不相交" in hint and "data-pptx-role='decoration'" in hint for hint in hints)
    assert any("补齐稳定 id 和 data-pptx-bounds='x y width height'" in hint for hint in hints)
    assert any("装饰层必须同时具备稳定 id 和有效的 data-pptx-bounds" in hint for hint in hints)
    assert any("减小字号" in hint and "<tspan" in hint and "安全边距" in hint for hint in hints)
    assert any("name 等于组 id" in hint and "坐标与可见 SVG 对齐" in hint for hint in hints)
    assert _repair_hints(["unknown issue"]) == []


@pytest.mark.parametrize(("output", "expected_error"), [
    (json.dumps({"svg": '<svg xmlns="http://www.w3.org/2000/svg"><style /></svg>'}), "禁止 <style> 元素"),
    (json.dumps({"svg": '<svg xmlns="http://www.w3.org/2000/svg"><g>'}), "XML 语法错误"),
    (MalformedModelResponse(reason="invalid_json"), "无法解析单页 JSON"),
    ("{", "无法解析单页 JSON"),
    (json.dumps({"svg": ""}), "缺少 <svg>"),
])
def test_invalid_svg_retries_the_page_then_exports(world, output, expected_error):
    corrected = json.dumps({"svg": (
        '<!-- sample tag <svg> -->'
        '<svg xmlns="http://www.w3.org/2000/svg"><text>已修正</text></svg>'
        '<!-- sample end tag </svg> -->'
    )})
    world.models.svg_responses = [output, corrected]
    job_id = _start(world, generation_flow="direct", native_charts_and_tables=False)
    _await(world, job_id, "done")
    first, second = world.models.svg_inputs
    assert first["slide"] == second["slide"]
    assert "previous_error" not in first
    assert expected_error in second["previous_error"]
    assert "所有标签属性统一使用单引号" in second["previous_error"]
    assert world.models.svg_options == [(31000, "disabled")] * 2
    assert world.adapter.operations == ["compact", "check", "export"]
    preview = world.client.get(f"{world.base}/{job_id}/slides/1/preview", headers=world.owner)
    assert preview.status_code == 200 and "已修正" in preview.text
    download = world.client.get(f"{world.base}/{job_id}/download", headers=world.owner)
    assert download.status_code == 200
    assert len(Presentation(io.BytesIO(download.content)).slides) == 1


def test_invalid_svg_stops_after_three_attempts(world):
    world.models.svg_responses = ["{}"] * 3
    job_id = _start(world, generation_flow="direct")
    result = _await(world, job_id, "failed")
    assert result["error_code"] == "svg_draw_failed"
    assert len(world.models.svg_inputs) == 3
    assert not world.adapter.operations


def test_catalog_and_source_permissions(world):
    response = world.client.get("/api/presentations/catalog", headers=world.owner)
    assert response.status_code == 200
    catalog = response.json()
    assert catalog["available"] and catalog["llm_ready"]
    assert catalog["default_preset_id"] == "engineering_blueprint"
    assert (len(catalog["presets"]), len(catalog["visual_styles"]), len(catalog["modes"])) == (6, 18, 5)
    assert catalog["supports_notebook_retrieval"] is False
    assert catalog["default_retrieval_level"] == "standard"
    assert [(level["id"], level["max_searches"], level["max_images"]) for level in catalog["retrieval_levels"]] == [
        ("light", 4, 6), ("standard", 10, 12), ("deep", 18, 18),
    ]
    world.adapter.ready = False
    catalog = world.client.get("/api/presentations/catalog", headers=world.owner).json()
    assert not catalog["available"]
    assert catalog["unavailable_reason"] == "ppt_master_scripts_missing"
    world.adapter.ready = True
    payload = {"answer_id": world.answer}
    assert world.client.post(world.base + "/from-answer", headers=world.reader, json=payload).status_code == 404
    other = world.client.post("/api/notebooks", headers=world.owner, json={"name": "Other notebook"}).json()["id"]
    assert world.client.post(
        f"/api/notebooks/{other}/presentations/from-answer", headers=world.owner, json=payload,
    ).status_code == 404
    for invalid in ({"visual_style": "../escape"}, {"mode": "invalid"}, {"preset_id": "invalid"}):
        assert world.client.post(
            world.base + "/from-answer", headers=world.owner, json={**payload, **invalid},
        ).status_code == 422


def test_outline_confirmation_preview_download_and_row_isolation(world):
    job_id = _start(world, generation_flow="outline_first", canvas_format="ppt43", native_charts_and_tables=False)
    url = f"{world.base}/{job_id}"
    planned = _await(world, job_id, "outline_ready")
    assert planned["total_pages"] == 1
    assert planned["outline"]["title"] == "原大纲"
    assert world.client.get(url + "/download", headers=world.owner).status_code == 404
    update = {
        "title": "已修改演示文稿", "subtitle": "备注",
        "slides": [{"slide_id": planned["outline"]["slides"][0]["slide_id"],
                    "page_number": 1, "role": "cover", "title": "已修改封面",
                    "key_points": ["已修改要点"], "speaker_notes": "已修改备注"}],
    }
    confirmed = world.client.post(url + "/confirm-outline", headers=world.owner, json=update)
    assert confirmed.status_code == 202, confirmed.text
    assert confirmed.json()["status"] == "generating"
    assert confirmed.json()["slides"] == [{
        "page_number": 1, "title": "已修改封面", "role": "cover",
        "speaker_notes": "已修改备注", "has_preview": False,
        "can_revert": False, "revision": 0,
    }]
    assert world.client.post(url + "/confirm-outline", headers=world.owner, json=update).status_code == 409
    done = _await(world, job_id, "done")
    assert done["download_ready"] and done["completed_pages"] == 1
    assert done["outline"] == {**planned["outline"], **update, "slides": [{
        **planned["outline"]["slides"][0], **update["slides"][0],
    }]}
    assert done["slides"] == [{
        "page_number": 1, "title": "已修改封面", "role": "cover",
        "speaker_notes": "已修改备注", "has_preview": True,
        "can_revert": False, "revision": 1,
    }]
    assert world.adapter.notes == "# Slide 1\n\n已修改备注"
    assert world.adapter.export_flags == [(True, False)]
    assert world.adapter.operations == ["compact", "check", "export"]
    preview = world.client.get(url + "/slides/1/preview", headers=world.owner)
    assert preview.status_code == 200
    assert preview.headers["content-type"] == "image/svg+xml"
    assert preview.headers["content-security-policy"] == "default-src 'none'; style-src 'unsafe-inline'; img-src data:; sandbox"
    assert preview.headers["x-content-type-options"] == "nosniff"
    assert preview.headers["cache-control"] == "no-store"
    assert "已修改封面" in preview.text and 'viewBox="0 0 1024 768"' in preview.text
    download = world.client.get(url + "/download", headers=world.owner)
    assert download.status_code == 200 and download.headers["content-type"] == _PPTX_TYPE
    assert download.headers["content-disposition"].startswith('attachment; filename="presentation.pptx"; filename*=UTF-8')
    assert download.content.startswith(b"PK")
    assert len(Presentation(io.BytesIO(download.content)).slides) == 1
    assert world.client.get(world.base, headers=world.owner, params={"answer_id": world.answer}).json()[0]["id"] == job_id
    assert world.client.get(world.base, headers=world.reader).json() == []
    for operation, suffix in (
        ("GET", ""), ("GET", "/slides/1/preview"), ("GET", "/download"), ("DELETE", ""),
    ):
        assert world.client.request(operation, url + suffix, headers=world.reader).status_code == 404
    assert world.client.delete(url, headers=world.owner).status_code == 204
    assert not _directory(world, job_id).exists()


@pytest.mark.parametrize("retry", [False, True])
def test_saved_outline_renders_after_originating_conversation_is_deleted(world, retry):
    job_id = _start(world, generation_flow="outline_first")
    draft = _await(world, job_id, "outline_ready")
    url = f"{world.base}/{job_id}"
    if retry:
        world.adapter.export_error = PptMasterToolError("test export failure")
        assert world.client.post(url + "/confirm-outline", headers=world.owner, json=draft["outline"]).status_code == 202
        assert _await(world, job_id, "failed")["error_code"] == "pptx_export_failed"
        world.adapter.export_error = None

    ask_state = world.repo._runtime.ask_state
    conversation_id = ask_state.answer_memory_source(world.answer)["conversation_id"]
    ask_state.delete_conversation(conversation_id)
    with pytest.raises(KeyError):
        ask_state.answer_memory_source(world.answer)

    world.models.workloads.clear()
    if retry:
        response = world.client.post(url + "/retry", headers=world.owner)
    else:
        response = world.client.post(url + "/confirm-outline", headers=world.owner, json=draft["outline"])
    assert response.status_code == 202, response.text
    done = _await(world, job_id, "done")
    assert done["download_ready"] and done["outline"] == draft["outline"]
    assert done["source_materials"] == draft["source_materials"]
    assert world.models.workloads == ["report_section"]
    input_source = world.models.svg_inputs[-1]["source"]
    assert input_source["question"] == draft["source_materials"]["question"]
    assert input_source["answer"] == draft["source_materials"]["answer"]


def test_revise_and_revert_one_page_with_notebook_evidence(world, monkeypatch):
    world.models.outline_pages = 2
    job_id = _start(world, generation_flow="direct")
    original = _await(world, job_id, "done")
    url = f"{world.base}/{job_id}"
    first_page = url + "/slides/1"
    other_page = url + "/slides/2"
    original_svg = world.client.get(first_page + "/preview", headers=world.owner).content
    original_pptx = world.client.get(url + "/download", headers=world.owner).content
    other_svg = world.client.get(other_page + "/preview", headers=world.owner).content
    directory = _directory(world, job_id)
    original_other_raw = (directory / "workspace/presentation/svg_output/02_content.svg").read_bytes()
    assert world.client.post(first_page + "/revert", headers=world.owner).status_code == 409

    def retrieve(notebook_id, query, *, user_id, cancel_event):
        assert (notebook_id, user_id) == (world.notebook_id, world.owner_profile.id)
        assert query == "新数据"
        assert model_interaction_is_private()
        assert not cancel_event.is_set()
        item = AskEvidenceItem(
            key="k1", kind="chunk", text="补充实验结果",
            anchor=AnswerAnchor(
                key="k1", object_id="", object_type="", label="新证据", source_id="new-source",
                element_id="new-element", source_file_name="实验.txt", location_label="第 2 段",
            ),
        )
        return AskEvidence(mode="chunk", evidence_kind="retrieval", items=[item, item])

    monkeypatch.setattr(world.repo._runtime.presentations, "_evidence_retriever", retrieve)
    revised_svg = json.dumps({"svg": "<svg xmlns='http://www.w3.org/2000/svg'><text>新封面</text></svg>"})
    world.models.svg_responses = [revised_svg, revised_svg]
    world.adapter.reject_first = True
    drawn = len(world.models.svg_inputs)
    payload = {"instruction": "突出新实验结果", "supplement_from_notebook": True, "supplement_query": "新数据"}
    assert world.client.post(first_page + "/revise", headers=world.reader, json=payload).status_code == 404
    assert world.client.post(first_page + "/revert", headers=world.reader).status_code == 404
    assert world.client.post(url + "/slides/3/revise", headers=world.owner, json=payload).status_code == 404
    response = world.client.post(first_page + "/revise", headers=world.owner, json=payload)
    assert response.status_code == 202, response.text
    assert response.json()["stage"] == "revising"
    revised = _await(world, job_id, "done")
    assert revised["revision_notice"] == ""
    original_revision = original["slides"][0]["revision"]
    assert revised["slides"] == [
        {**original["slides"][0], "revision": original_revision + 1, "can_revert": True}, original["slides"][1],
    ]
    *_, citation = revised["source_materials"]["citations"]
    assert revised["source_materials"]["citations"] == [*original["source_materials"]["citations"], citation]
    assert (citation["source_id"], citation["element_id"], citation["quoted_span"]) == (
        "new-source", "new-element", "补充实验结果",
    )
    request, repair = world.models.svg_inputs[drawn:]
    assert (request["slide"]["page_number"], repair["slide"]["page_number"]) == (1, 1)
    assert world.adapter.compacted_pages[-2:] == [["01_cover.svg"], ["01_cover.svg"]]
    assert request["instruction"] == payload["instruction"] and "原封面" in request["current_svg"]
    assert request["extra_evidence"] == [citation]
    assert repair["blocking_errors"] == [_OVERLAP_ERROR]
    assert any("互不相交" in hint for hint in repair["repair_hints"])
    assert "新封面" in world.client.get(first_page + "/preview", headers=world.owner).text
    assert world.client.get(other_page + "/preview", headers=world.owner).content == other_svg
    meta = json.loads((directory / "meta.json").read_text())
    project = (directory / meta["pptx_path"]).parent.parent
    assert (project / "svg_output/02_content.svg").read_bytes() == original_other_raw
    revision_pptx = world.client.get(url + "/download", headers=world.owner).content
    assert "新封面" in Presentation(io.BytesIO(revision_pptx)).core_properties.title

    drawn = len(world.models.svg_inputs)
    tool_calls = len(world.adapter.operations)
    response = world.client.post(first_page + "/revert", headers=world.owner)
    assert response.status_code == 200, response.text
    assert response.json()["slides"][0] == {**original["slides"][0], "revision": original_revision + 2}
    assert len(world.models.svg_inputs) == drawn
    assert world.adapter.operations[tool_calls:] == ["check", "export"]
    assert world.client.get(first_page + "/preview", headers=world.owner).content == original_svg
    restored_pptx = world.client.get(url + "/download", headers=world.owner).content
    assert restored_pptx != revision_pptx
    assert Presentation(io.BytesIO(restored_pptx)).core_properties.title == Presentation(io.BytesIO(original_pptx)).core_properties.title
    assert world.client.post(first_page + "/revert", headers=world.owner).status_code == 409


@pytest.mark.parametrize("cancel", [False, True])
def test_failed_or_cancelled_revision_keeps_original_artifacts(world, monkeypatch, cancel):
    job_id = _start(world, generation_flow="direct")
    original = _await(world, job_id, "done")
    url = f"{world.base}/{job_id}"
    page_url = url + "/slides/1"
    original_svg = world.client.get(page_url + "/preview", headers=world.owner).content
    original_pptx = world.client.get(url + "/download", headers=world.owner).content
    entered = threading.Event()

    def fail_finalize(project, *, cancel_event):
        entered.set()
        if cancel:
            assert cancel_event.wait(_WAIT)
        raise PptMasterToolError("private finalize detail")

    monkeypatch.setattr(world.adapter, "finalize_svgs", fail_finalize)
    world.models.svg_responses = [json.dumps({"svg": "<svg xmlns='http://www.w3.org/2000/svg'><text>新封面</text></svg>"})]
    assert world.client.post(page_url + "/revise", headers=world.owner, json={"instruction": "改标题"}).status_code == 202
    assert entered.wait(_WAIT)
    if cancel:
        assert world.client.post(url + "/cancel", headers=world.owner).status_code == 200
    restored = _await(world, job_id, "done")
    assert restored["download_ready"] and restored["slides"][0]["revision"] == original["slides"][0]["revision"]
    assert not restored["slides"][0]["can_revert"]
    if cancel:
        assert restored["revision_notice"] == "已取消本次单页修改，已保留原幻灯片。"
    else:
        assert "处理幻灯片时出错" in restored["revision_notice"]
        assert "private finalize detail" not in restored["revision_notice"]
    assert world.client.get(page_url + "/preview", headers=world.owner).content == original_svg
    download = world.client.get(url + "/download", headers=world.owner)
    assert download.status_code == 200 and download.content == original_pptx
    workspace = _directory(world, job_id) / "workspace"
    assert (workspace / "presentation/svg_output/01_cover.svg").read_bytes() == original_svg
    assert not list((workspace / "history/slide_1").iterdir())


def test_revisions_keep_the_three_most_recent_page_snapshots(world):
    job_id = _start(world, generation_flow="direct")
    original_revision = _await(world, job_id, "done")["slides"][0]["revision"]
    page_url = f"{world.base}/{job_id}/slides/1"
    for number in range(1, 5):
        world.models.svg_responses = [
            json.dumps({"svg": f"<svg xmlns='http://www.w3.org/2000/svg'><text>版本 {number}</text></svg>"}),
        ]
        assert world.client.post(page_url + "/revise", headers=world.owner, json={"instruction": "改标题"}).status_code == 202
        assert _await(world, job_id, "done")["slides"][0]["revision"] == original_revision + number
    history = _directory(world, job_id) / "workspace/history/slide_1"
    assert len(list(history.iterdir())) == 3
    for number in (3, 2, 1):
        assert world.client.post(page_url + "/revert", headers=world.owner).status_code == 200
        assert f"版本 {number}" in world.client.get(page_url + "/preview", headers=world.owner).text
    assert world.client.post(page_url + "/revert", headers=world.owner).status_code == 409


def _framework_payload(job, slides, **overrides):
    return {
        "title": job["outline"]["title"], "subtitle": job["outline"]["subtitle"],
        "slides": [{**slide, "page_number": page} for page, slide in enumerate(slides, 1)],
        **overrides,
    }


def test_framework_reorders_legacy_slides_and_exports_notes_offline(world, monkeypatch):
    world.models.outline_pages = 3
    job_id = _start(world, generation_flow="direct")
    original = _await(world, job_id, "done")
    assert len({slide["slide_id"] for slide in original["outline"]["slides"] if slide["slide_id"]}) == 3
    directory = _directory(world, job_id)
    meta_path = directory / "meta.json"
    meta = json.loads(meta_path.read_text())
    for slide in meta["outline"]["slides"]:
        del slide["slide_id"]
    meta_path.write_text(json.dumps(meta))
    legacy = _get(world, job_id)
    first, _, third = legacy["outline"]["slides"]
    assert (first["slide_id"], third["slide_id"]) == ("legacy-p1", "legacy-p3")
    url = f"{world.base}/{job_id}"
    original_previews = [world.client.get(f"{url}/slides/{page}/preview", headers=world.owner).content for page in (3, 1)]
    calls = list(world.models.workloads)
    monkeypatch.setattr(world.models, "configured", lambda _: False)
    monkeypatch.setattr(world.repo._runtime.presentations, "_evidence_retriever", pytest.fail)
    payload = _framework_payload(legacy, [{**third, "speaker_notes": "更新备注"}, first], supplement_from_notebook=True)
    response = world.client.post(url + "/framework", headers=world.owner, json=payload)
    assert response.status_code == 202, response.text
    assert response.json()["stage"] == "updating_framework"
    updated = _await(world, job_id, "done")
    assert updated["outline"]["slides"] == payload["slides"]
    assert world.models.workloads == calls
    assert [slide["revision"] for slide in updated["slides"]] == [
        original["slides"][2]["revision"] + 1, original["slides"][0]["revision"] + 1,
    ]
    for page, expected in enumerate(original_previews, 1):
        assert world.client.get(f"{url}/slides/{page}/preview", headers=world.owner).content == expected
    assert world.client.get(f"{url}/slides/3/preview", headers=world.owner).status_code == 404
    downloaded = world.client.get(url + "/download", headers=world.owner)
    assert downloaded.status_code == 200
    deck = Presentation(io.BytesIO(downloaded.content))
    assert [slide.shapes[0].text for slide in deck.slides] == ["第 3 页", "原封面"]
    assert [slide.notes_slide.notes_text_frame.text for slide in deck.slides] == ["更新备注", "原备注"]
    assert not updated["revision_notice"]


def test_reordered_preview_revision_exceeds_previous_destination_revision(world):
    world.models.outline_pages = 2
    job_id = _start(world, generation_flow="direct")
    original = _await(world, job_id, "done")
    url = f"{world.base}/{job_id}"
    response = world.client.post(url + "/slides/1/revise", headers=world.owner, json={"instruction": "修改封面"})
    assert response.status_code == 202, response.text
    revised = _await(world, job_id, "done")
    previous_destination, previous_source = (slide["revision"] for slide in revised["slides"])
    assert previous_destination == original["slides"][0]["revision"] + 1 == previous_source + 1
    page_two = world.client.get(url + "/slides/2/preview", headers=world.owner)
    assert page_two.status_code == 200

    payload = _framework_payload(revised, list(reversed(revised["outline"]["slides"])))
    assert world.client.post(url + "/framework", headers=world.owner, json=payload).status_code == 202
    updated = _await(world, job_id, "done")
    assert updated["slides"][0]["revision"] == previous_destination + 1
    assert world.client.get(url + "/slides/1/preview", headers=world.owner).content == page_two.content


def test_framework_draws_only_inserted_and_edited_slides_with_page_evidence(world, monkeypatch):
    world.models.outline_pages = 3
    job_id = _start(world, generation_flow="direct")
    original = _await(world, job_id, "done")
    url = f"{world.base}/{job_id}"
    first, second, third = original["outline"]["slides"]
    directory = _directory(world, job_id)
    raw = (directory / "workspace/presentation/svg_output/03_content.svg").read_bytes()
    original_previews = [world.client.get(f"{url}/slides/{page}/preview", headers=world.owner).content for page in (1, 3)]
    queries = []

    def retrieve(notebook_id, query, *, user_id, cancel_event):
        assert (notebook_id, user_id) == (world.notebook_id, world.owner_profile.id)
        assert model_interaction_is_private()
        assert not cancel_event.is_set()
        queries.append(query)
        item = AskEvidenceItem(
            key="k1", kind="chunk", text="共同证据",
            anchor=AnswerAnchor(key="k1", object_id="", object_type="", label="来源", source_id="s1", element_id="e1"),
        )
        return AskEvidence(mode="chunk", evidence_kind="retrieval", items=[item, item])

    monkeypatch.setattr(world.repo._runtime.presentations, "_evidence_retriever", retrieve)
    drawn = len(world.models.svg_inputs)
    payload = _framework_payload(
        original, [first, {**second, "slide_id": "", "title": "插入页"}, {**second, "key_points": ["新要点"]}, third],
        supplement_from_notebook=True,
    )
    assert world.client.post(url + "/framework", headers=world.owner, json=payload).status_code == 202
    updated = _await(world, job_id, "done")
    drawings = world.models.svg_inputs[drawn:]
    assert [call["slide"]["page_number"] for call in drawings] == [2, 3]
    assert world.adapter.compacted_pages[-1] == ["02_content.svg", "03_content.svg"]
    assert all(call["deck"]["palette"] == original["outline"]["palette"] for call in drawings)
    assert [query.splitlines()[0] for query in queries] == ["插入页", second["title"]]
    citations = updated["source_materials"]["citations"][len(original["source_materials"]["citations"]):]
    assert len(citations) == 1
    assert [call["extra_evidence"] for call in drawings] == [citations, citations]
    assert updated["outline"]["slides"][1]["slide_id"] not in {"", first["slide_id"], second["slide_id"], third["slide_id"]}
    assert updated["slides"][0]["revision"] == original["slides"][0]["revision"]
    for page, expected in zip((1, 4), original_previews, strict=True):
        assert world.client.get(f"{url}/slides/{page}/preview", headers=world.owner).content == expected
    meta = json.loads((directory / "meta.json").read_text())
    assert ((directory / meta["pptx_path"]).parent.parent / "svg_output/04_content.svg").read_bytes() == raw


def test_framework_supplement_fits_ask_without_truncating_slide_content(world, monkeypatch):
    job_id = _start(world, generation_flow="direct")
    original = _await(world, job_id, "done")
    slide = {
        **original["outline"]["slides"][0],
        "key_points": [f"{number}." + "实验数据" * 125 for number in range(8)],
        "visual_notes": "布局详情" * 125,
    }
    items = [slide["title"], *slide["key_points"], slide["visual_notes"]]
    assert len("\n".join(items)) > ASK_QUESTION_MAX_CHARS
    queries = []

    def retrieve(notebook_id, payload, *, user_id, cancel_event):
        queries.append(payload.question)
        return AskEvidence(mode="chunk", evidence_kind="none")

    monkeypatch.setattr(world.repo._runtime, "ask_service", lambda: SimpleNamespace(ask_evidence=retrieve))
    payload = _framework_payload(original, [slide, *original["outline"]["slides"][1:]], supplement_from_notebook=True)
    response = world.client.post(f"{world.base}/{job_id}/framework", headers=world.owner, json=payload)
    assert response.status_code == 202, response.text
    updated = _await(world, job_id, "done")
    assert not updated["revision_notice"]
    assert updated["outline"]["slides"] == payload["slides"]
    assert len(queries) == 1 and len(queries[0]) <= ASK_QUESTION_MAX_CHARS
    assert queries[0].splitlines()[0] == slide["title"]
    assert set(queries[0].splitlines()).issubset(items)
    assert updated["download_ready"]


@pytest.mark.parametrize("options", [{"visual_style": "ink-wash"}, {"canvas_format": "ppt43"}])
def test_framework_redraws_all_slides_after_style_or_canvas_change(world, options):
    world.models.outline_pages = 2
    job_id = _start(world, generation_flow="direct")
    original = _await(world, job_id, "done")
    drawn = len(world.models.svg_inputs)
    url = f"{world.base}/{job_id}"
    payload = _framework_payload(original, original["outline"]["slides"], **options)
    assert world.client.post(url + "/framework", headers=world.owner, json=payload).status_code == 202
    updated = _await(world, job_id, "done")
    assert [call["slide"]["page_number"] for call in world.models.svg_inputs[drawn:]] == [1, 2]
    assert updated["style_config"] == {**original["style_config"], **options}
    if options.get("canvas_format"):
        assert list(world.adapter.canvas_formats.values()) == ["ppt169", "ppt43"]
        assert 'viewBox="0 0 1024 768"' in world.client.get(url + "/slides/1/preview", headers=world.owner).text


@pytest.mark.parametrize("cancel", [False, True])
def test_framework_failure_or_cancel_discards_stage_and_keeps_download(world, monkeypatch, cancel):
    job_id = _start(world, generation_flow="direct")
    original = _await(world, job_id, "done")
    url = f"{world.base}/{job_id}"
    download = url + "/download"
    preview = url + "/slides/1/preview"
    pptx = world.client.get(download, headers=world.owner).content
    svg = world.client.get(preview, headers=world.owner).content
    started = threading.Event()
    release = threading.Event()

    def fail_export(project, *, with_notes, native_charts_and_tables, cancel_event):
        started.set()
        assert (cancel_event if cancel else release).wait(_WAIT)
        raise PptMasterToolError("private export error")

    monkeypatch.setattr(world.adapter, "export_pptx", fail_export)
    payload = _framework_payload(original, original["outline"]["slides"], title="未发布的新标题")
    assert world.client.post(url + "/framework", headers=world.owner, json=payload).status_code == 202
    assert started.wait(_WAIT)
    assert world.client.get(download, headers=world.owner).content == pptx
    if cancel:
        assert world.client.post(url + "/cancel", headers=world.owner).status_code == 200
    else:
        release.set()
    restored = _await(world, job_id, "done")
    assert restored["outline"] == original["outline"]
    assert restored["slides"] == original["slides"]
    assert "已保留原演示文稿" in restored["revision_notice"]
    assert ("已取消" in restored["revision_notice"]) == cancel
    assert "private export error" not in restored["revision_notice"]
    assert world.client.get(download, headers=world.owner).content == pptx
    assert world.client.get(preview, headers=world.owner).content == svg
    assert not list((_directory(world, job_id) / "workspace/builds").iterdir())


def test_framework_requires_ownership_and_returns_displayable_validation_errors(world):
    job_id = _start(world, generation_flow="direct")
    original = _await(world, job_id, "done")
    url = f"{world.base}/{job_id}/framework"
    payload = _framework_payload(original, original["outline"]["slides"])
    assert world.client.post(url, headers=world.reader, json=payload).status_code == 404
    malformed = world.client.post(url, headers=world.owner, content="{")
    assert malformed.status_code == 422
    assert malformed.headers["X-User-Message"] == "1"
    first = payload["slides"][0]
    for invalid in (
        {"slides": []}, {"canvas_format": "square"}, {"visual_style": "unknown"}, {"mode": "unknown"},
        {"slides": [{**first, "page_number": 2}]}, {"slides": [{**first, "image_refs": ["../lost.png"]}]},
        {"slides": [first, {**first, "page_number": 2}]},
    ):
        response = world.client.post(url, headers=world.owner, json={**payload, **invalid})
        assert response.status_code == 422, response.text
        assert response.headers["X-User-Message"] == "1"
        assert response.json()["detail"] == malformed.json()["detail"]


def test_svg_draw_failure_reports_page_after_three_attempts(world):
    world.models.outline_pages = 2
    first_svg = json.dumps({"svg": "<svg xmlns='http://www.w3.org/2000/svg'><text>封面</text></svg>"})
    world.models.svg_responses = [first_svg, *[MalformedModelResponse(reason="invalid_json")] * 3]
    failed = _await(world, _start(world, generation_flow="direct"), "failed")
    assert failed["error_code"] == "svg_draw_failed"
    assert "第 2 页绘制未能生成有效图形（已自动重试）" in failed["user_message"]
    assert "精简该页要点" in failed["user_message"]
    assert [call["slide"]["page_number"] for call in world.models.svg_inputs] == [1, 2, 2, 2]
    assert "export" not in world.adapter.operations


def test_quality_failure_reports_sorted_page_numbers(world):
    world.models.outline_pages = 4
    world.adapter.quality_errors = {"04_content.svg": ["private detail"], "02_content.svg": ["private detail"]}
    failed = _await(world, _start(world, generation_flow="direct", native_charts_and_tables=False), "failed")
    assert failed["error_code"] == "svg_quality_failed"
    assert "第 2、4 页未通过版面与图形质量检查" in failed["user_message"]
    assert "精简对应页文字" in failed["user_message"]
    assert "private detail" not in failed["user_message"]
    assert world.adapter.operations == ["compact", "check"] * (get_settings().ppt_master_max_repair_rounds + 1)


@pytest.mark.parametrize(("stage", "error", "code", "reason"), [
    ("export", "private export detail", "pptx_export_failed", "联系管理员检查导出工具"),
    ("export", "ppt_master_timeout", "tool_timeout", "演示文稿处理超时，建议减少页数后重试。"),
    ("quality", "ppt_master_timeout", "tool_timeout", "演示文稿处理超时，建议减少页数后重试。"),
])
def test_tool_failure_reports_export_failure_or_timeout(world, stage, error, code, reason):
    setattr(world.adapter, f"{stage}_error", PptMasterToolError(error))
    failed = _await(world, _start(world, generation_flow="direct"), "failed")
    assert failed["error_code"] == code
    assert reason in failed["user_message"]
    assert error not in failed["user_message"]


def test_direct_quality_repair_stamps_before_each_check(world, monkeypatch):
    world.adapter.reject_first = True
    world.models.svg_responses = [
        json.dumps({"svg": f"<svg xmlns='http://www.w3.org/2000/svg'><text>{title}</text></svg>"})
        for title in ("原封面", "修复后封面")
    ]
    exporting = threading.Event()
    finish_export = threading.Event()
    original_export = world.adapter.export_pptx

    def wait_for_preview(project, **kwargs):
        exporting.set()
        assert finish_export.wait(_WAIT)
        return original_export(project, **kwargs)

    monkeypatch.setattr(world.adapter, "export_pptx", wait_for_preview)
    job_id = _start(world, generation_flow="direct", visual_style="ink-wash", mode="narrative", with_notes=False)
    try:
        assert exporting.wait(_WAIT)
        building = _get(world, job_id)
        assert building["status"] == "generating"
        assert building["slides"][0]["revision"] == 1
        preview = world.client.get(f"{world.base}/{job_id}/slides/1/preview", headers=world.owner)
        assert preview.status_code == 200
        assert "修复后封面" in preview.text
    finally:
        finish_export.set()
    done = _await(world, job_id, "done")
    assert done["slides"][0]["revision"] == 2
    assert done["style_config"]["visual_style"] == "ink-wash"
    assert done["style_config"]["mode"] == "narrative"
    assert done["slides"][0]["speaker_notes"] == ""
    assert world.models.workloads == ["report_outline", "report_section", "report_section"]
    assert world.models.drawn_titles == ["原封面", "原封面"]
    repair, = world.models.repairs
    assert repair["blocking_errors"] == [_OVERLAP_ERROR]
    assert any("互不相交" in hint for hint in repair["repair_hints"])
    assert "原封面" in repair["svg_to_repair"]
    assert world.adapter.operations == ["compact", "stamp", "check", "compact", "stamp", "check", "export"]
    assert world.adapter.export_flags == [(False, True)]


def test_retry_failed_drawing_reuses_outline_and_cleans_workspace(world, tmp_path):
    job_id = _start(world, generation_flow="outline_first")
    draft = _await(world, job_id, "outline_ready")
    url = f"{world.base}/{job_id}"
    workspace = _directory(world, job_id) / "workspace"
    image = workspace / "images" / "kept.png"
    Image.new("RGB", (64, 48), "navy").save(image)
    outline = draft["outline"]
    outline["slides"][0]["image_refs"] = [image.name]
    world.adapter.export_error = PptMasterToolError("private export detail")
    assert world.client.post(url + "/confirm-outline", headers=world.owner, json=outline).status_code == 202
    failed = _await(world, job_id, "failed")
    assert failed["error_code"] == "pptx_export_failed"
    stale = workspace / "presentation" / "stale.txt"
    stale.touch()
    (workspace / "stale-workspace.txt").touch()
    skill_dir = tmp_path / "shared-ppt-master"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text("ppt-master", encoding="utf-8")
    skill_link = workspace / ".ppt-master"
    skill_link.symlink_to(skill_dir, target_is_directory=True)
    world.adapter.export_error = None
    world.models.workloads.clear()

    response = world.client.post(url + "/retry", headers=world.owner)
    assert response.status_code == 202, response.text
    retried = response.json()
    assert (retried["id"], retried["status"], retried["stage"]) == (job_id, "generating", "drawing")
    assert retried["outline"] == failed["outline"]
    assert (retried["completed_pages"], retried["total_pages"]) == (0, 1)
    assert [(slide["has_preview"], slide["revision"]) for slide in retried["slides"]] == [(False, 0)]
    assert retried["error_code"] == retried["user_message"] == ""
    assert _await(world, job_id, "done")["download_ready"]
    assert world.models.workloads == ["report_section"]
    assert not stale.exists()
    assert not (workspace / "stale-workspace.txt").exists()
    assert not skill_link.is_symlink()
    assert (skill_dir / "SKILL.md").read_text(encoding="utf-8") == "ppt-master"
    assert (workspace / "presentation" / "images" / image.name).read_bytes() == image.read_bytes()
    listed = world.client.get(world.base, headers=world.owner)
    assert listed.status_code == 200
    assert [job["id"] for job in listed.json()] == [job_id]

    conflict = world.client.post(url + "/retry", headers=world.owner)
    assert conflict.status_code == 409
    assert conflict.json()["detail"] == "当前状态无法重新生成，请刷新列表查看最新进度。"

    skill_link.symlink_to(skill_dir, target_is_directory=True)
    assert world.client.delete(url, headers=world.owner).status_code == 204
    assert not workspace.exists()
    assert (skill_dir / "SKILL.md").read_text(encoding="utf-8") == "ppt-master"


def test_activity_log_is_bounded_and_retry_clears_it(world, monkeypatch):
    jobs = world.repo._runtime.presentations
    original_plan = jobs._engine.plan

    def plan(*args, progress):
        for number in range(34):
            progress("", 0, f"正在读取第 {number} 份文档")
            progress("", 0, f"正在读取第 {number} 份文档")
        return original_plan(*args)

    monkeypatch.setattr(jobs._engine, "plan", plan)
    world.adapter.export_error = PptMasterToolError("private export detail")
    job_id = _start(world, generation_flow="direct")
    failed = _await(world, job_id, "failed")
    activity = failed["activity_log"]
    assert [(item["stage"], item["message"]) for item in activity] == [
        ("", f"正在读取第 {number} 份文档") for number in range(4, 34)
    ]
    assert all(datetime.fromisoformat(item["timestamp"]).tzinfo is not None for item in activity)
    world.adapter.export_error = None
    response = world.client.post(f"{world.base}/{job_id}/retry", headers=world.owner)
    assert response.status_code == 202, response.text
    assert response.json()["activity_log"] == []
    assert _await(world, job_id, "done")["activity_log"] == []


@pytest.mark.parametrize("source_materials", ["current", "missing", "null"])
def test_retry_failed_planning_replans_on_the_same_record(world, source_materials):
    world.models.outline_responses = [MalformedModelResponse(reason="invalid_json")] * 2
    job_id = _start(world, generation_flow="direct")
    failed = _await(world, job_id, "failed")
    assert failed["outline"] is None
    directory = _directory(world, job_id)
    if source_materials != "current":
        path = directory / "meta.json"
        meta = json.loads(path.read_text())
        if source_materials == "missing":
            del meta["source_materials"]
        else:
            meta["source_materials"] = None
        path.write_text(json.dumps(meta))
    workspace = directory / "workspace"
    stale = workspace / "images" / "stale.png"
    stale.touch()
    world.models.workloads.clear()

    response = world.client.post(f"{world.base}/{job_id}/retry", headers=world.owner)
    assert response.status_code == 202, response.text
    retried = response.json()
    assert (retried["id"], retried["status"], retried["stage"]) == (job_id, "planning", "planning")
    assert retried["outline"] is None
    done = _await(world, job_id, "done")
    assert done["download_ready"]
    assert done["source_materials"] == (failed["source_materials"] if source_materials == "current" else None)
    assert world.models.workloads == ["report_outline", "report_section"]
    assert not stale.exists()
    listed = world.client.get(world.base, headers=world.owner)
    assert listed.status_code == 200
    assert [job["id"] for job in listed.json()] == [job_id]


def test_retry_cancelled_outline_with_missing_images_replans(world):
    job_id = _start(world, generation_flow="outline_first")
    draft = _await(world, job_id, "outline_ready")
    url = f"{world.base}/{job_id}"
    image = _directory(world, job_id) / "workspace" / "images" / "missing.png"
    Image.new("RGB", (64, 48), "navy").save(image)
    outline = draft["outline"]
    outline["slides"][0]["image_refs"] = [image.name]
    world.models.block_sections = True
    assert world.client.post(url + "/confirm-outline", headers=world.owner, json=outline).status_code == 202
    assert world.models.section_started.wait(_WAIT)
    assert world.client.post(url + "/retry", headers=world.owner).status_code == 409
    assert world.client.post(url + "/cancel", headers=world.owner).status_code == 200
    cancelled = _await(world, job_id, "cancelled")
    assert cancelled["outline"]["slides"][0]["image_refs"] == [image.name]
    image.unlink()

    response = world.client.post(url + "/retry", headers=world.owner)
    assert response.status_code == 202, response.text
    retried = response.json()
    assert (retried["id"], retried["status"], retried["outline"]) == (job_id, "planning", None)
    assert _await(world, job_id, "outline_ready")["outline"]["slides"][0]["image_refs"] == []


def test_retry_requires_permission_group_membership_and_job_ownership(world):
    job_id = _start(world)
    _await(world, job_id, "outline_ready")
    url = f"{world.base}/{job_id}"
    assert world.client.post(url + "/cancel", headers=world.owner).json()["status"] == "cancelled"
    assert world.client.post(url + "/retry", headers=world.reader).status_code == 404
    assert world.repo._runtime.groups.remove_member(world.access_group_id, world.owner_profile.id)
    assert world.client.post(url + "/retry", headers=world.owner).status_code == 403


def test_parsed_source_image_is_copied_and_fallback_preview_embeds_it(world):
    token = set_request_user(world.owner_profile)
    try:
        source, = world.repo.upload_sources(
            world.notebook_id, [UploadedSourceFile("figure.md", "text/markdown", b"Figure evidence")],
            scheduler=lambda _: None,
        )
        image = io.BytesIO()
        Image.new("RGB", (64, 48), "navy").save(image, format="PNG")
        original = image.getvalue()
        asset = AssetService(world.repo).save_source_image(
            world.notebook_id, source.id, "figure.png", "image/png", original, world.owner_profile.id,
        )
    finally:
        reset_request_user(token)
    world.answer = save_owned_answer(
        world.repo, world.notebook_id, world.owner_profile.id, "What does the figure show?",
        AskResponse(conclusion="A measured example", answer="A measured example [1].", citations=[
            Citation(label="Figure", source_id=source.id, element_id="figure", source_file_name="figure.md", location_label="p1",
                     quoted_span="64 by 48", images=[CitationImage(element_id="figure", asset_id=asset["id"])]),
        ]),
    )
    job_id = _start(world, generation_flow="direct")
    done = _await(world, job_id, "done")
    assert done["source_materials"] == {
        "kind": "answer", "question": "What does the figure show?", "answer": "A measured example [1].",
        "citations": [{
            "label": "Figure", "source_id": source.id, "element_id": "figure", "source_file_name": "figure.md",
            "location_label": "p1", "quoted_span": "64 by 48",
        }],
        "image_count": 1,
    }
    directory = _directory(world, job_id)
    assert json.loads((directory / "meta.json").read_text())["source_materials"] == done["source_materials"]
    listed = world.client.get(world.base, headers=world.owner)
    assert listed.status_code == 200
    assert listed.json()[0]["id"] == job_id
    assert "source_materials" not in listed.json()[0]
    assert done["source_materials"]["answer"] not in listed.text
    assert world.models.images == [{"filename": "image_1.png", "width": 64, "height": 48}]
    workspace = _directory(world, job_id) / "workspace"
    assert (workspace / "images" / "image_1.png").read_bytes() == original
    assert (workspace / "presentation" / "images" / "image_1.png").read_bytes() == original
    preview = world.client.get(f"{world.base}/{job_id}/slides/1/preview", headers=world.owner)
    assert preview.status_code == 200
    assert "data:image/png;base64," in preview.text
    assert "../images/" not in preview.text


def test_presentation_detail_reads_legacy_metadata(world):
    job_id = _start(world)
    _await(world, job_id, "outline_ready")
    path = _directory(world, job_id) / "meta.json"
    meta = json.loads(path.read_text())
    assert meta.pop("source_materials")["question"] == "How does this work?"
    assert meta["style_config"].pop("notebook_retrieval_enabled") is True
    assert meta["style_config"].pop("notebook_retrieval_level") == "standard"
    path.write_text(json.dumps(meta))
    detail = _get(world, job_id)
    assert detail["source_materials"] is None
    assert detail["style_config"]["notebook_retrieval_enabled"] is True
    assert detail["style_config"]["notebook_retrieval_level"] == "standard"


def test_outline_and_running_cancellation_and_delete(world):
    draft = _start(world)
    _await(world, draft, "outline_ready")
    cancelled = world.client.post(f"{world.base}/{draft}/cancel", headers=world.owner)
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
    world.models.block_sections = True
    running = _start(world, generation_flow="direct")
    assert world.models.section_started.wait(_WAIT)
    assert _get(world, running)["status"] == "generating"
    assert world.client.post(f"{world.base}/{running}/cancel", headers=world.owner).status_code == 200
    assert not _await(world, running, "cancelled")["download_ready"]
    assert world.adapter.operations == []
    assert world.client.delete(f"{world.base}/{running}", headers=world.owner).status_code == 204
    assert not _directory(world, running).exists()

    world.models.section_started.clear()
    deleting = _start(world, generation_flow="direct")
    assert world.models.section_started.wait(_WAIT)
    assert world.client.delete(f"{world.base}/{deleting}", headers=world.owner).status_code == 204
    assert world.client.get(f"{world.base}/{deleting}", headers=world.owner).status_code == 404
    _until(_directory(world, deleting).exists, lambda exists: not exists)


def test_permanent_notebook_delete_drains_presentation_worker_and_fences_new_work(world, monkeypatch):
    completed = _start(world, generation_flow="direct")
    _await(world, completed, "done")
    jobs = world.repo._runtime.presentations
    active = {}
    started, release_worker = threading.Event(), threading.Event()

    def execute(directory, initial, event, *args):
        active.update(directory=directory, event=event)
        started.set()
        assert release_worker.wait(_WAIT)
        # Model/tool code can still write while responding to cancellation.
        (directory / "workspace" / "late.svg").write_text("<svg/>", encoding="utf-8")
        return {}

    monkeypatch.setattr(jobs, "_execute", execute)
    running = _start(world, generation_flow="direct")
    runtime = world.repo._runtime
    owner = world.owner_profile.id
    parent = _directory(world, running).parent
    try:
        assert started.wait(_WAIT)
        job = runtime.notebook_delete_jobs.request(world.notebook_id, owner)
        runtime.notebook_delete.run(job["id"])
        assert not runtime.notebook_delete_jobs.notebook_exists(world.notebook_id)
        assert not _directory(world, completed).exists()
        assert active["event"].is_set()
        assert active["directory"].is_dir()
        assert json.loads((active["directory"] / "meta.json").read_bytes())["deleted"]
        with pytest.raises(PresentationNotFound):
            jobs.start_from_answer(
                notebook_id=world.notebook_id, user_id=owner, answer_source={},
                req=PresentationCreateFromAnswerRequest(answer_id=world.answer),
            )
    finally:
        release_worker.set()
    _until(parent.exists, lambda exists: not exists)


def test_permanent_notebook_delete_without_presentation_workers_sweeps_files(world, monkeypatch):
    runtime = world.repo._runtime
    monkeypatch.setattr(runtime.notebook_delete, "_purge_presentations", None)
    directory = _directory(world, "untracked")
    directory.mkdir(parents=True)
    (directory / "presentation.pptx").write_bytes(b"orphaned export")
    job = runtime.notebook_delete_jobs.request(world.notebook_id, world.owner_profile.id)
    runtime.notebook_delete.run(job["id"])
    assert not runtime.notebook_delete_jobs.notebook_exists(world.notebook_id)
    assert not directory.parent.exists()


def test_offline_repo_preserves_interrupted_jobs_until_startup_recovery(world):
    pending = {}
    for status in ("planning", "generating"):
        job_id = _start(world)
        _await(world, job_id, "outline_ready")
        path: Path = _directory(world, job_id) / "meta.json"
        meta = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps({**meta, "status": status}), encoding="utf-8")
        pending[path] = path.read_bytes()
    revision_id = _start(world, generation_flow="direct")
    _await(world, revision_id, "done")
    directory = _directory(world, revision_id)
    meta_path = directory / "meta.json"
    build = directory / "workspace" / "builds" / "active_revision"
    build.mkdir(parents=True)
    marker = build / "drawing.svg"
    marker.write_text("<svg/>", encoding="utf-8")
    meta = json.loads(meta_path.read_bytes())
    meta.update(status="generating", stage="revising",
                slide_change={"id": build.name, "page": 1, "revise": True})
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    pending[meta_path] = meta_path.read_bytes()

    offline = SQLiteRepository(get_settings())
    try:
        assert {file: file.read_bytes() for file in pending} == pending
        assert marker.read_text(encoding="utf-8") == "<svg/>"
        _recover_presentations(offline)
    finally:
        offline.close()

    assert not build.exists()
    revision = _get(world, revision_id)
    assert revision["status"] == "done" and revision["download_ready"]
    assert "服务重启" in revision["revision_notice"]
    jobs = world.client.get(world.base, headers=world.owner).json()
    interrupted = [job for job in jobs if job["id"] != revision_id]
    assert len(interrupted) == 2
    for job in interrupted:
        assert job["status"] == "failed" and job["error_code"] == "interrupted"
        assert job["user_message"] == "服务重启导致演示文稿生成中断，请重新生成。"


def test_compact_svg_styles_skips_missing_tool_and_handles_tool_failure(tmp_path, monkeypatch, caplog):
    adapter = PptMasterAdapter(tmp_path, "", 10)
    script = "scripts/compact_svg_styles.py"
    event = threading.Event()
    calls = []
    failure = PptMasterToolError("tool error")

    def run_script(path, args, *, cwd, cancel_event):
        calls.append((path, args, cwd, cancel_event))
        raise failure

    monkeypatch.setattr(adapter, "_run_script", run_script)
    adapter.compact_svg_styles(tmp_path, cancel_event=event)
    assert not calls

    (tmp_path / script).parent.mkdir()
    (tmp_path / script).touch()
    adapter.compact_svg_styles(tmp_path, cancel_event=event)
    assert calls == [(script, [str(tmp_path / "svg_output"), "--inplace"], tmp_path, event)]
    assert [record.getMessage() for record in caplog.records] == ["presentation_svg_compact_fallback"]

    failure = PresentationCancelled()
    with pytest.raises(PresentationCancelled):
        adapter.compact_svg_styles(tmp_path, cancel_event=event)


def test_quality_report_distinguishes_native_export_blockers(tmp_path, monkeypatch):
    adapter = PptMasterAdapter(None, "", 10)
    validation = tmp_path / "validation"
    validation.mkdir()
    issue = "Table label missing in JSON (blocks --native-charts-and-tables export)"

    def run_checker(*args, **kwargs):
        (validation / "svg_quality_report.json").write_text(json.dumps({
            "schema": "ppt-master.svg-quality-report.v1", "stage": "final",
            "summary": {"errors": 0},
            "categories": {
                "blocking": {"issues": []},
                "introduced": {"issues": [
                    {"file": "svg_output/01_cover.svg", "message": issue},
                    {"file": "svg_output/02_content.svg", "message": "Advisory only"},
                ]},
            },
        }), encoding="utf-8")
        return 0, ""

    monkeypatch.setattr(adapter, "_run_script", run_checker)
    assert adapter.check_svg_quality(tmp_path).passed
    native = adapter.check_svg_quality(tmp_path, native_charts_and_tables=True)
    assert not native.passed
    assert native.blocking_errors_by_file == {"01_cover.svg": [issue]}


def test_svg_validation_rejects_pattern_fill_overlay():
    from app.models.presentations import PresentationSlideOutline
    from app.services.presentations.engine import _normalize_and_validate_svg

    slide = PresentationSlideOutline(page_number=1, role="cover", title="封面")
    svg = (
        "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 1280 720' lang='zh-CN' "
        "data-pptx-page-role='cover'>"
        "<defs><pattern id='grid' width='40' height='40' patternUnits='userSpaceOnUse'>"
        "<path d='M40 0H0V40' fill='none' stroke='#8FC1E3'/></pattern></defs>"
        "<rect x='0' y='0' width='1280' height='720' fill='url(#grid)'/>"
        "</svg>"
    )
    with pytest.raises(ValueError, match="pattern"):
        _normalize_and_validate_svg(svg, slide, "ppt169", set())


def test_harness_worker_env_omits_official_deepseek_base_url(tmp_path):
    from app.services.presentations.harness_engine import _build_worker_env

    for official in ("https://api.deepseek.com", "https://api.deepseek.com/v1/"):
        env = _build_worker_env(
            tmp_path, "/usr/bin/python3", SimpleNamespace(base_url=official, api_key="test-key"),
        )
        assert "DEEPSEEK_BASE_URL" not in env
        assert env["DEEPSEEK_API_KEY"] == "test-key"
    custom = _build_worker_env(
        tmp_path, "/usr/bin/python3", SimpleNamespace(base_url="https://proxy.example/v1", api_key="test-key"),
    )
    assert custom["DEEPSEEK_BASE_URL"] == "https://proxy.example/v1"


def test_retry_unconfirmed_outline_returns_to_outline_review(world):
    job_id = _start(world, generation_flow="outline_first")
    draft = _await(world, job_id, "outline_ready")
    url = f"{world.base}/{job_id}"
    assert world.client.post(url + "/cancel", headers=world.owner).status_code == 200
    assert _get(world, job_id)["status"] == "cancelled"
    world.models.workloads.clear()

    response = world.client.post(url + "/retry", headers=world.owner)
    assert response.status_code == 202, response.text
    retried = response.json()
    assert (retried["id"], retried["status"], retried["stage"]) == (job_id, "outline_ready", "outline_ready")
    assert retried["outline"] == draft["outline"]
    assert world.models.workloads == []


def test_harness_local_worker_error_does_not_open_circuit_breaker(tmp_path, monkeypatch):
    from app.services.presentations import harness_engine

    class _FakeProc:
        pid = 999999
        returncode = 0

        def __init__(self, payload: dict):
            self.stdin = io.StringIO()
            self.stdout = io.StringIO(json.dumps(payload) + "\n")

        def poll(self):
            return 0

        def wait(self):
            return 0

    monkeypatch.setattr(
        harness_engine.subprocess, "Popen", lambda *args, **kwargs: _FakeProc({"type": "error", "error_type": "local_failed"}),
    )
    with pytest.raises(harness_engine._HarnessLocalError):
        harness_engine._run_worker(
            {"cwd": str(tmp_path), "request_timeout_seconds": 5.0}, {}, threading.Event(), lambda *_: None,
        )

    monkeypatch.setattr(
        harness_engine.subprocess, "Popen",
        lambda *args, **kwargs: _FakeProc({"type": "error", "error_type": "provider_failed"}),
    )
    with pytest.raises(harness_engine.PresentationGenerationError) as exc_info:
        harness_engine._run_worker(
            {"cwd": str(tmp_path), "request_timeout_seconds": 5.0}, {}, threading.Event(), lambda *_: None,
        )
    assert not isinstance(exc_info.value, harness_engine._HarnessLocalError)


def test_harness_page_timeout_respects_operator_settings(harness_presentation):
    job = harness_presentation
    job.settings.ppt_harness_timeout_seconds = 3600.0
    job.settings.ppt_harness_base_timeout_seconds = 900.0
    job.settings.ppt_harness_per_slide_timeout_seconds = 600.0
    engine = job.engine(lambda *_: "")
    assert engine._effective_timeout_seconds(slide_count=3) == 2700.0
    assert engine._effective_timeout_seconds(slide_count=10) == 3600.0


def test_harness_worker_suspends_idle_timeout_while_model_streams(tmp_path, monkeypatch):
    from app.services.presentations import harness_engine, harness_worker

    emitted = []
    monkeypatch.setattr(harness_worker, "_send", emitted.append)
    monkeypatch.setattr(harness_worker, "_last_heartbeat", 0.0)
    monkeypatch.setattr(harness_worker, "_model_pending", False)
    harness_worker._notify(SimpleNamespace(payload={"event": {"type": "request/context"}}))
    harness_worker._notify(SimpleNamespace(payload={"event": {"type": "step/end"}}))
    assert emitted == [
        {"type": "heartbeat", "model_pending": True},
        {"type": "heartbeat", "model_pending": False},
    ]

    class _SlowStreamingProc:
        pid = 999998
        returncode = 0

        def __init__(self):
            self.stdin = io.StringIO()
            self._lines = iter([
                json.dumps({"type": "heartbeat", "model_pending": True}) + "\n",
                "DELAY",
                json.dumps({"type": "heartbeat", "model_pending": False}) + "\n",
                json.dumps({"type": "done", "finish_reason": "completed", "final_response": "OK"}) + "\n",
            ])
            self.stdout = self

        def __iter__(self):
            for item in self._lines:
                if item == "DELAY":
                    time.sleep(0.25)
                    continue
                yield item

        def close(self):
            pass

        def poll(self):
            return 0

        def wait(self):
            return 0

    monkeypatch.setattr(harness_engine.subprocess, "Popen", lambda *args, **kwargs: _SlowStreamingProc())
    result = harness_engine._run_worker(
        {"cwd": str(tmp_path), "request_timeout_seconds": 3.0, "idle_timeout_seconds": 0.1},
        {}, threading.Event(), lambda *_: False,
    )
    assert result == "OK"


def test_harness_plan_recovers_valid_outline_on_timeout(harness_presentation):
    job = harness_presentation

    def run_valid(_request, _env, _event, _activity):
        (job.workspace / "outline.json").write_text(job.outline.model_dump_json(), encoding="utf-8")
        raise PresentationGenerationError("tool_timeout", "生成超时")

    outline = job.engine(run_valid).plan(job.workspace, "nb-1", job.source, job.config, job.event)
    assert [slide.title for slide in outline.slides] == ["封面", "内容"]
    assert all(slide.slide_id for slide in outline.slides)

    (job.workspace / "outline.json").write_text("{truncated", encoding="utf-8")

    def run_broken(_request, _env, _event, _activity):
        raise PresentationGenerationError("tool_timeout", "生成超时")

    with pytest.raises(PresentationGenerationError, match="tool_timeout"):
        job.engine(run_broken).plan(job.workspace, "nb-1", job.source, job.config, job.event)


def test_harness_generate_continues_after_timeout_and_preserves_valid_slides(harness_presentation):
    job = harness_presentation
    outline = PresentationOutline.model_validate({"title": "续跑演示", "slides": [
        {"page_number": 1, "slide_id": "s1", "role": "cover", "title": "封面", "speaker_notes": "备注一"},
        {"page_number": 2, "slide_id": "s2", "role": "content", "title": "核心", "speaker_notes": "备注二"},
        {"page_number": 3, "slide_id": "s3", "role": "ending", "title": "总结", "speaker_notes": "备注三"},
    ]})
    calls: list[str] = []
    progress_events: list[tuple[str, int, str]] = []

    def run(_request, _env, _event, _activity):
        brief = (job.workspace / "generate_brief.md").read_text(encoding="utf-8")
        calls.append(brief)
        attempt = len(calls)
        if attempt == 1:
            project = job.adapter.init_workspace(job.workspace, "presentation", job.config.canvas_format)
            (project / "svg_output" / slide_name(outline.slides[0])).write_text(
                _harness_svg(outline.slides[0]), encoding="utf-8",
            )
            (project / "svg_output" / slide_name(outline.slides[1])).write_text("<svg truncated", encoding="utf-8")
            raise PresentationGenerationError("tool_timeout", "超时")
        project = job.workspace / "presentation"
        if attempt == 2:
            assert "不要重新运行 project_manager.py init" in brief
            assert "01_cover.svg" in brief
            assert "02_content.svg, 03_ending.svg" in brief
            assert not (project / "svg_output" / slide_name(outline.slides[1])).exists()
            (project / "svg_output" / slide_name(outline.slides[1])).write_text(
                _harness_svg(outline.slides[1]), encoding="utf-8",
            )
            # Simulate killing mid-write while accidentally editing an earlier valid page.
            (project / "svg_output" / slide_name(outline.slides[0])).write_text("<svg broken", encoding="utf-8")
            raise PresentationGenerationError("tool_timeout", "超时")
        assert attempt == 3
        assert "01_cover.svg, 02_content.svg" in brief
        assert "03_ending.svg" in brief
        assert "封面" in (project / "svg_output" / slide_name(outline.slides[0])).read_text(encoding="utf-8")
        (project / "svg_output" / slide_name(outline.slides[2])).write_text(
            _harness_svg(outline.slides[2]), encoding="utf-8",
        )
        return "完成"

    path, previews = job.engine(run).generate(
        job.workspace, job.source, job.config, outline, job.event,
        lambda stage, count, message="", previews=None: progress_events.append((stage, count, message)),
    )
    assert len(calls) == 3
    assert previews.keys() == {1, 2, 3}
    deck = Presentation(path)
    assert len(deck.slides) == 3
    assert [slide.notes_slide.notes_text_frame.text for slide in deck.slides] == ["备注一", "备注二", "备注三"]
    assert any("已保留 1 / 3 页" in msg and "第 1/3 次续跑" in msg for _, _, msg in progress_events)
    assert any("已保留 2 / 3 页" in msg and "第 2/3 次续跑" in msg for _, _, msg in progress_events)


def test_harness_generate_continues_to_repair_quality_errors_after_timeout(harness_presentation):
    job = harness_presentation
    job.adapter.quality_errors = {"02_content.svg": ["text overflow outside bounds"]}
    calls: list[str] = []
    progress_events: list[tuple[str, int, str]] = []

    def run(_request, _env, _event, _activity):
        brief = (job.workspace / "generate_brief.md").read_text(encoding="utf-8")
        calls.append(brief)
        if len(calls) == 1:
            _harness_project(job)
            raise PresentationGenerationError("tool_timeout", "超时")
        assert "text overflow outside bounds" in brief
        assert "不要重新运行 project_manager.py init" in brief
        job.adapter.quality_errors = {}
        return "完成"

    path, previews = job.engine(run).generate(
        job.workspace, job.source, job.config, job.outline, job.event,
        lambda stage, count, message="", previews=None: progress_events.append((stage, count, message)),
    )
    assert len(calls) == 2
    assert previews.keys() == {1, 2}
    assert len(Presentation(path).slides) == 2
    assert any(stage == "repairing" and "修复版面质量问题" in msg for stage, _, msg in progress_events)


@pytest.mark.parametrize(("max_continuations", "draw_on_second", "expected_calls"), [
    (3, False, 2),
    (1, True, 2),
])
def test_harness_generate_stops_without_progress_or_at_continuation_limit(
    harness_presentation, max_continuations, draw_on_second, expected_calls,
):
    job = harness_presentation
    job.settings.ppt_harness_max_continuations = max_continuations
    outline = PresentationOutline.model_validate({"title": "上限测试", "slides": [
        {"page_number": 1, "slide_id": "s1", "role": "cover", "title": "封面"},
        {"page_number": 2, "slide_id": "s2", "role": "content", "title": "内容"},
        {"page_number": 3, "slide_id": "s3", "role": "ending", "title": "结束"},
    ]})
    calls = 0

    def run(_request, _env, _event, _activity):
        nonlocal calls
        calls += 1
        if calls == 1:
            project = job.adapter.init_workspace(job.workspace, "presentation", job.config.canvas_format)
            (project / "svg_output" / slide_name(outline.slides[0])).write_text(
                _harness_svg(outline.slides[0]), encoding="utf-8",
            )
        elif calls == 2 and draw_on_second:
            project = job.workspace / "presentation"
            (project / "svg_output" / slide_name(outline.slides[1])).write_text(
                _harness_svg(outline.slides[1]), encoding="utf-8",
            )
        raise PresentationGenerationError("tool_timeout", "超时")

    with pytest.raises(PresentationGenerationError) as exc_info:
        job.engine(run).generate(
            job.workspace, job.source, job.config, outline, job.event, lambda *_a, **_kw: None,
        )
    assert exc_info.value.code == "tool_timeout"
    assert "已保留当前已完成页面" in exc_info.value.message
    assert calls == expected_calls
    assert (job.workspace / "presentation" / "svg_output" / slide_name(outline.slides[0])).is_file()


def test_harness_retry_resumes_from_preserved_partial_slides(world, harness_presentation, monkeypatch):
    job = harness_presentation
    job.settings.ppt_harness_max_continuations = 0
    jobs = world.repo._runtime.presentations
    outline = PresentationOutline.model_validate({"title": "断点重试", "slides": [
        {"page_number": 1, "slide_id": "s1", "role": "cover", "title": "封面", "speaker_notes": "首段"},
        {"page_number": 2, "slide_id": "s2", "role": "content", "title": "内容", "speaker_notes": "次段"},
    ]})
    attempts = 0
    briefs: list[str] = []

    def run(request, _env, _event, _activity):
        nonlocal attempts
        workspace = Path(request["cwd"])
        if (workspace / "plan_brief.md").exists() and not (workspace / "generate_brief.md").exists():
            return outline.model_dump_json()
        attempts += 1
        brief = (workspace / "generate_brief.md").read_text(encoding="utf-8")
        briefs.append(brief)
        if attempts == 1:
            project = job.adapter.init_workspace(workspace, "presentation", job.config.canvas_format)
            (project / "svg_output" / slide_name(outline.slides[0])).write_text(
                _harness_svg(outline.slides[0]), encoding="utf-8",
            )
            (project / "svg_output" / slide_name(outline.slides[1])).write_text("<svg corrupt", encoding="utf-8")
            (workspace / "stale.tmp").write_text("stale", encoding="utf-8")
            raise PresentationGenerationError("tool_timeout", "超时")
        project = workspace / "presentation"
        assert "不要重新运行 project_manager.py init" in brief
        assert "01_cover.svg" in brief and "02_content.svg" in brief
        assert not (workspace / "stale.tmp").exists()
        assert not (project / "svg_output" / slide_name(outline.slides[1])).exists()
        (project / "svg_output" / slide_name(outline.slides[1])).write_text(
            _harness_svg(outline.slides[1]), encoding="utf-8",
        )
        return "完成"

    engine = HarnessPptEngine(
        settings=job.settings, models=SimpleNamespace(registry=job.registry), adapter=job.adapter,
        source_files=SimpleNamespace(storage_dir=world.storage), sources=SimpleNamespace(image_asset_rows=lambda _ids: []),
        asset_reader=None, runner=run,
    )
    monkeypatch.setattr(jobs, "_engine", engine)
    monkeypatch.setattr("app.services.presentations.jobs.harness_sdk_available", lambda: True)

    job_id = _start(world, generation_flow="direct")
    failed = _await(world, job_id, "failed")
    assert failed["error_code"] == "tool_timeout"
    assert "已保留当前已完成页面" in failed["user_message"]

    retried_resp = world.client.post(f"{world.base}/{job_id}/retry", headers=world.owner)
    assert retried_resp.status_code == 202, retried_resp.text
    retried = retried_resp.json()
    assert (retried["status"], retried["stage"], retried["completed_pages"], retried["total_pages"]) == (
        "generating", "drawing", 1, 2,
    )
    done = _await(world, job_id, "done")
    assert done["download_ready"] is True
    assert attempts == 2
    assert any("已保留上次完成的 1 / 2 页" in entry["message"] for entry in done["activity_log"])


def test_harness_retry_with_all_valid_slides_exports_without_reinvoking_harness(world, harness_presentation, monkeypatch):
    job = harness_presentation
    job.settings.ppt_harness_max_continuations = 0
    jobs = world.repo._runtime.presentations
    outline = job.outline
    generate_calls = 0

    def run(request, _env, _event, _activity):
        nonlocal generate_calls
        workspace = Path(request["cwd"])
        if (workspace / "plan_brief.md").exists() and not (workspace / "generate_brief.md").exists():
            return outline.model_dump_json()
        generate_calls += 1
        project = job.adapter.init_workspace(workspace, "presentation", job.config.canvas_format)
        for slide in outline.slides:
            (project / "svg_output" / slide_name(slide)).write_text(_harness_svg(slide), encoding="utf-8")
            (project / "notes" / Path(slide_name(slide)).with_suffix(".md")).write_text(
                slide.speaker_notes, encoding="utf-8",
            )
        return "完成"

    job.adapter.export_error = PptMasterToolError("transient export failure")
    engine = HarnessPptEngine(
        settings=job.settings, models=SimpleNamespace(registry=job.registry), adapter=job.adapter,
        source_files=SimpleNamespace(storage_dir=world.storage), sources=SimpleNamespace(image_asset_rows=lambda _ids: []),
        asset_reader=None, runner=run,
    )
    monkeypatch.setattr(jobs, "_engine", engine)
    monkeypatch.setattr("app.services.presentations.jobs.harness_sdk_available", lambda: True)

    job_id = _start(world, generation_flow="direct")
    failed = _await(world, job_id, "failed")
    assert failed["error_code"] == "pptx_export_failed"
    assert generate_calls == 1

    job.adapter.export_error = None
    retried_resp = world.client.post(f"{world.base}/{job_id}/retry", headers=world.owner)
    assert retried_resp.status_code == 202
    assert retried_resp.json()["completed_pages"] == 2
    done = _await(world, job_id, "done")
    assert done["download_ready"] is True
    assert generate_calls == 1


def test_harness_framework_update_continues_after_timeout_preserving_kept_bytes(harness_presentation):
    job = harness_presentation
    outline = PresentationOutline.model_validate({"title": "框架续跑", "slides": [
        {"page_number": 1, "slide_id": "s1", "role": "cover", "title": "保留封面", "speaker_notes": "一"},
        {"page_number": 2, "slide_id": "s2", "role": "content", "title": "旧内容A", "speaker_notes": "二"},
        {"page_number": 3, "slide_id": "s3", "role": "ending", "title": "旧结束", "speaker_notes": "三"},
    ]})
    project = job.adapter.init_workspace(job.workspace, "presentation", job.config.canvas_format)
    for slide in outline.slides:
        (project / "svg_output" / slide_name(slide)).write_text(_harness_svg(slide), encoding="utf-8")
    kept_bytes = (project / "svg_output" / slide_name(outline.slides[0])).read_bytes() + b"\n"
    (project / "svg_output" / slide_name(outline.slides[0])).write_bytes(kept_bytes)

    new_outline = outline.model_copy(update={"slides": [
        outline.slides[0],
        outline.slides[1].model_copy(update={"title": "新内容A"}),
        outline.slides[2].model_copy(update={"title": "新结束"}),
    ]})
    briefs: list[str] = []
    activities: list[str] = []

    def run(_request, _env, _event, _activity):
        brief = (project / "framework_brief.md").read_text(encoding="utf-8")
        briefs.append(brief)
        if len(briefs) == 1:
            assert "02_content.svg" in brief and "03_ending.svg" in brief
            (project / "svg_output" / "02_content.svg").write_text(
                _harness_svg(new_outline.slides[1]), encoding="utf-8",
            )
            raise PresentationGenerationError("tool_timeout", "超时")
        assert "02_content.svg" in brief and "03_ending.svg" in brief
        assert "已保留在 svg_output/ 中" in brief
        (project / "svg_output" / "03_ending.svg").write_text(
            _harness_svg(new_outline.slides[2]), encoding="utf-8",
        )
        return "完成"

    pptx, previews, reused = job.engine(run).update_framework(
        project, old_config=job.config, new_config=job.config, old_outline=outline, new_outline=new_outline,
        source=job.source, extra_evidence_by_slide={}, event=job.event, progress=lambda *_: None,
        on_activity=activities.append,
    )
    assert len(briefs) == 2
    assert reused == {1: True, 2: False, 3: False}
    assert (project / "svg_output" / slide_name(outline.slides[0])).read_bytes() == kept_bytes
    assert previews.keys() == {1, 2, 3}
    assert len(Presentation(pptx).slides) == 3
    assert any("已保留 1 / 2 页重绘结果" in msg for msg in activities)


def test_harness_continuation_discards_damaged_project_image_and_invalidates_dependent_slide(harness_presentation):
    job = harness_presentation
    calls = 0

    def run(_request, _env, _event, _activity):
        nonlocal calls
        calls += 1
        if calls == 1:
            project = job.adapter.init_workspace(job.workspace, "presentation", job.config.canvas_format)
            (project / "images" / "broken.png").write_bytes(b"truncated-png")
            (project / "svg_output" / slide_name(job.outline.slides[0])).write_text(
                _harness_svg(job.outline.slides[0]), encoding="utf-8",
            )
            (project / "svg_output" / slide_name(job.outline.slides[1])).write_text(
                _harness_svg(job.outline.slides[1], '<image href="../images/broken.png" width="20" height="12" />'),
                encoding="utf-8",
            )
            raise PresentationGenerationError("tool_timeout", "超时")
        project = job.workspace / "presentation"
        assert not (project / "images" / "broken.png").exists()
        assert (project / "svg_output" / slide_name(job.outline.slides[0])).is_file()
        assert not (project / "svg_output" / slide_name(job.outline.slides[1])).exists()
        (project / "svg_output" / slide_name(job.outline.slides[1])).write_text(
            _harness_svg(job.outline.slides[1]), encoding="utf-8",
        )
        return "完成"

    path, previews = job.engine(run).generate(
        job.workspace, job.source, job.config, job.outline, job.event, lambda *_a, **_kw: None,
    )
    assert calls == 2
    assert previews.keys() == {1, 2}
    assert len(Presentation(path).slides) == 2


def test_harness_retry_preserves_staged_retrieval_citations_and_image_count(world, harness_presentation, monkeypatch):
    job = harness_presentation
    job.settings.ppt_harness_max_continuations = 0
    jobs = world.repo._runtime.presentations
    outline = job.outline
    retrieved = [{
        "label": "[9]", "source_id": "src-ret", "element_id": "el-ret",
        "source_file_name": "补充文档.pdf", "location_label": "第 3 页", "quoted_span": "超时前检索到的关键数据",
    }]

    class _RecordingHarnessEngine(HarnessPptEngine):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.attempts = 0

        def generate(
            self, workspace, source, config, outline, event, progress, *,
            notebook_id="", user_id="", on_citations=None, on_activity=None,
        ):
            self.attempts += 1
            if self.attempts == 1:
                assert on_citations is not None
                on_citations(retrieved, 1)
                project = job.adapter.init_workspace(workspace, "presentation", config.canvas_format)
                for slide in outline.slides:
                    (project / "svg_output" / slide_name(slide)).write_text(_harness_svg(slide), encoding="utf-8")
                raise PresentationGenerationError("tool_timeout", "超时")
            return super().generate(
                workspace, source, config, outline, event, progress,
                notebook_id=notebook_id, user_id=user_id, on_citations=on_citations, on_activity=on_activity,
            )

    def run(request, _env, _event, _activity):
        workspace = Path(request["cwd"])
        if (workspace / "plan_brief.md").exists() and not (workspace / "generate_brief.md").exists():
            return outline.model_dump_json()
        raise AssertionError("resumed complete valid deck should export without re-running harness")

    engine = _RecordingHarnessEngine(
        settings=job.settings, models=SimpleNamespace(registry=job.registry), adapter=job.adapter,
        source_files=SimpleNamespace(storage_dir=world.storage), sources=SimpleNamespace(image_asset_rows=lambda _ids: []),
        asset_reader=None, runner=run,
    )
    monkeypatch.setattr(jobs, "_engine", engine)
    monkeypatch.setattr("app.services.presentations.jobs.harness_sdk_available", lambda: True)

    job_id = _start(world, generation_flow="direct")
    failed = _await(world, job_id, "failed")
    assert failed["error_code"] == "tool_timeout"
    assert all(c["quoted_span"] != "超时前检索到的关键数据" for c in failed["source_materials"]["citations"])

    retried = world.client.post(f"{world.base}/{job_id}/retry", headers=world.owner)
    assert retried.status_code == 202
    done = _await(world, job_id, "done")
    assert done["download_ready"] is True
    assert done["source_materials"]["image_count"] == 1
    assert any(c["quoted_span"] == "超时前检索到的关键数据" for c in done["source_materials"]["citations"])


def test_harness_continuation_rejects_truncated_jpeg_and_deeply_nested_svg(harness_presentation, monkeypatch):
    job = harness_presentation
    buffer = io.BytesIO()
    Image.new("RGB", (64, 64), "crimson").save(buffer, format="JPEG")
    full_jpeg = buffer.getvalue()
    truncated_jpeg = full_jpeg[: len(full_jpeg) // 2]

    project = job.adapter.init_workspace(job.workspace, "presentation", job.config.canvas_format)
    (project / "images" / "photo.jpg").write_bytes(truncated_jpeg)
    (project / "svg_output" / slide_name(job.outline.slides[0])).write_text(
        _harness_svg(job.outline.slides[0]), encoding="utf-8",
    )
    (project / "svg_output" / slide_name(job.outline.slides[1])).write_text(
        _harness_svg(job.outline.slides[1], '<image href="../images/photo.jpg" width="20" height="12" />'),
        encoding="utf-8",
    )
    engine = job.engine(lambda *_args: "完成")
    preserved = engine.prepare_resumable_workspace(job.workspace, job.config, job.outline)
    assert preserved is not None
    _, valid_names = preserved
    assert valid_names == {slide_name(job.outline.slides[0])}
    assert not (project / "images" / "photo.jpg").exists()
    assert not (project / "svg_output" / slide_name(job.outline.slides[1])).exists()

    # Deeply nested SVG raising RecursionError during validation must be treated as invalid, not crash retry.
    from app.services.presentations import harness_engine as he

    original_validate = he._normalize_and_validate_svg
    target_slide_title = job.outline.slides[1].title

    def validate_with_recursion(svg, slide, canvas, images):
        if slide.title == target_slide_title:
            raise RecursionError("maximum recursion depth exceeded")
        return original_validate(svg, slide, canvas, images)

    (project / "svg_output" / slide_name(job.outline.slides[1])).write_text(
        _harness_svg(job.outline.slides[1]), encoding="utf-8",
    )
    monkeypatch.setattr(he, "_normalize_and_validate_svg", validate_with_recursion)
    preserved = engine.prepare_resumable_workspace(job.workspace, job.config, job.outline)
    assert preserved is not None
    assert preserved[1] == {slide_name(job.outline.slides[0])}
    assert not (project / "svg_output" / slide_name(job.outline.slides[1])).exists()


def test_harness_automatic_continuation_carries_retrieved_citations(harness_presentation, monkeypatch):
    job = harness_presentation
    retrieved = [{
        "label": "[8]", "source_id": "src-c1", "element_id": "el-c1",
        "source_file_name": "补充来源.pdf", "location_label": "第 2 页", "quoted_span": "第一轮查到的引文",
    }]

    class _FakeBridge:
        def __init__(self, citations):
            self.budget = (4, 6)
            self.remaining_budget = (3, 6)
            self.retrieved_citations = list(citations)
            self.fetched_images = []
            self.socket_path = job.workspace / "fake.sock"
            self.token = "tok"
            self.suspend_model_slot = None

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return None

        def mirror_to(self, _dir):
            return False

    round_count = 0
    bridges = [_FakeBridge(retrieved), _FakeBridge([])]

    def run(_request, _env, _event, _activity):
        nonlocal round_count
        round_count += 1
        if round_count == 1:
            project = job.adapter.init_workspace(job.workspace, "presentation", job.config.canvas_format)
            (project / "svg_output" / slide_name(job.outline.slides[0])).write_text(
                _harness_svg(job.outline.slides[0]), encoding="utf-8",
            )
            raise PresentationGenerationError("tool_timeout", "超时")
        materials = json.loads((job.workspace / "source_materials.json").read_text(encoding="utf-8"))
        assert any(c.get("quoted_span") == "第一轮查到的引文" for c in materials["citations"])
        project = job.workspace / "presentation"
        (project / "svg_output" / slide_name(job.outline.slides[1])).write_text(
            _harness_svg(job.outline.slides[1]), encoding="utf-8",
        )
        return "完成"

    engine = job.engine(run)
    monkeypatch.setattr(engine, "_notebook_bridge", lambda *args, **kwargs: bridges.pop(0))
    path, previews = engine.generate(
        job.workspace, job.source, job.config, job.outline, job.event, lambda *_a, **_kw: None,
        notebook_id="nb-1", user_id="u-1",
    )
    assert round_count == 2
    assert previews.keys() == {1, 2}
    assert len(Presentation(path).slides) == 2
