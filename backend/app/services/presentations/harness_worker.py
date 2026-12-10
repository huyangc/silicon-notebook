"""Run one Harness request in the presentation engine's allowlisted environment."""

from __future__ import annotations

import json
import os
import re
import shlex
import sys
from collections.abc import Iterator
from pathlib import PurePosixPath
from time import monotonic
from typing import NamedTuple


class _PresentationToolActivity(NamedTuple):
    stage: str
    message: str


_HEADLESS_ANSWER = "不要向用户提问，请依据 BRIEF.md、outline.json 和 source_materials.json 自主完成任务。"
_HEARTBEAT_INTERVAL_SECONDS = 5.0
_last_heartbeat = 0.0
_READING_DOCS = _PresentationToolActivity("", message="正在阅读 ppt-master 规范与视觉风格文档")
_NOTES = _PresentationToolActivity("exporting", message="正在整理逐页演讲备注")
_SHELL_TOKEN = re.compile(r'''\s+|\#.*|[;&|<>]+|(?:'[^']*'|"(?:\\.|[^"\\])*"|\\.|[^\s'"\\;&|<>()`])+''')
_SCRIPT_ACTIVITIES = {
    "project_manager.py": _PresentationToolActivity("drawing", message="正在初始化演示文稿工作区"),
    "text_measure.py": _PresentationToolActivity("drawing", message="正在校准字体与排版宽度（text_measure.py）"),
    "compact_svg_styles.py": _PresentationToolActivity("drawing", message="正在压缩并规范 SVG 样式（compact_svg_styles.py）"),
    "stamp_native_fallbacks.py": _PresentationToolActivity("checking", message="正在同步原生图表与表格指纹（stamp_native_fallbacks.py）"),
    "svg_quality_checker.py": _PresentationToolActivity("checking", message="正在运行版面与图形质量检查（svg_quality_checker.py）"),
    "total_md_split.py": _NOTES,
    "finalize_svg.py": _PresentationToolActivity("exporting", message="正在生成最终预览图形（finalize_svg.py）"),
    "svg_to_pptx.py": _PresentationToolActivity("exporting", message="正在导出 PPTX 文件（svg_to_pptx.py）"),
}


def _send(message: dict) -> None:
    print(json.dumps(message, ensure_ascii=False, separators=(",", ":")), flush=True)


def _answer_question(request, _cancelled) -> dict:
    return {
        "answers": [
            {"id": question["id"], "selected": [], "custom": _HEADLESS_ANSWER}
            for question in request.questions
        ],
    }


def _path_activity(path: PurePosixPath, *, writing: bool) -> _PresentationToolActivity | None:
    if not writing:
        if path.name == "SKILL.md" or {"references", "visual-styles", "modes"}.intersection(path.parts):
            return _READING_DOCS
        return None
    if path.name == "outline.json":
        return _PresentationToolActivity("planning", message="正在写入演示文稿大纲（outline.json）")
    if path.parent.name == "notes" and path.suffix == ".md":
        return _NOTES
    if match := re.fullmatch(r"([0-9]{2})_(cover|toc|section|content|ending)\.svg", path.name):
        return _PresentationToolActivity("drawing", message=f"正在绘制第 {int(match[1])} 页（{path.name}）")
    return None


def _shell_activity(words: list[str]) -> _PresentationToolActivity | None:
    paths = [PurePosixPath(shlex.split(word)[0]) for word in words]
    executable = paths[0].name
    if executable in _SCRIPT_ACTIVITIES:
        return _SCRIPT_ACTIVITIES[executable]
    if len(paths) > 1 and (
        re.fullmatch(r"python(?:[23](?:\.[0-9]+)?)?", executable)
        or executable in {"$PPT_MASTER_PYTHON_BIN", "${PPT_MASTER_PYTHON_BIN}"}
    ):
        return _SCRIPT_ACTIVITIES.get(paths[1].name)
    if executable in {"cat", "tee"}:
        for index, word in enumerate(words[:-1]):
            if word in {">", ">>"}:
                return _path_activity(paths[index + 1], writing=True)
        if executable == "tee":
            return _path_activity(paths[1], writing=True) if len(paths) > 1 else None
    if executable in {"cat", "head", "tail", "sed"}:
        for path in paths[1:]:
            if activity := _path_activity(path, writing=False):
                return activity
    return None


def _command_activities(command: str) -> Iterator[_PresentationToolActivity]:
    # Keep quoted text opaque and leave heredoc bodies out of command recognition.
    for line in command.splitlines():
        tokens = _SHELL_TOKEN.findall(line)
        if "".join(tokens) != line:
            return
        words: list[str] = []
        for token in tokens:
            if token.startswith("#"):
                break
            if token.isspace():
                continue
            if token not in {";", "&&", "||", "|", "&"}:
                words.append(token)
                continue
            if words and (activity := _shell_activity(words)):
                yield activity
            words.clear()
        if words and (activity := _shell_activity(words)):
            yield activity
        if any(token.startswith("<<") for token in tokens):
            return


def _call_activities(event: dict) -> Iterator[_PresentationToolActivity]:
    name = event.get("name")
    arguments = event.get("arguments")
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except ValueError:
            return
    if not isinstance(arguments, dict):
        return
    command = arguments.get("command")
    if name == "skill" and arguments.get("name") == "ppt-master":
        yield _READING_DOCS
    elif name == "bash" and isinstance(command, str):
        yield from _command_activities(command)
    elif name == "str_replace_editor" and isinstance(path := arguments.get("path"), str):
        if command in ("view", "create", "str_replace", "insert"):
            if activity := _path_activity(PurePosixPath(path), writing=command != "view"):
                yield activity


_MODEL_START_EVENTS = frozenset({"request/context", "step/start"})
_MODEL_SETTLE_EVENTS = frozenset({"assistant/attempt", "step/end", "turn/end", "tool/call", "tool/result"})
_model_pending = False


def _notify(notification, last: tuple[str, str] | None = None) -> tuple[str, str] | None:
    global _last_heartbeat, _model_pending
    event = notification.payload.get("event")
    event_type = event.get("type") if isinstance(event, dict) else ""
    if event_type == "tool/call":
        for stage, message in _call_activities(event):
            if (stage, message) != last:
                _send({"type": "activity", "stage": stage, "message": message})
                last = stage, message
    next_pending = _model_pending
    if event_type in _MODEL_START_EVENTS:
        next_pending = True
    elif event_type in _MODEL_SETTLE_EVENTS:
        next_pending = False
    now = monotonic()
    if next_pending != _model_pending or now - _last_heartbeat >= _HEARTBEAT_INTERVAL_SECONDS:
        _model_pending = next_pending
        _last_heartbeat = now
        _send({"type": "heartbeat", "model_pending": _model_pending})
    return last


def main() -> None:
    try:
        from deepseek_harness import DeepSeekHarness, DeepSeekHarnessConfig

        request = json.loads(sys.stdin.readline())
        prompt = request.pop("prompt")
        request.pop("idle_timeout_seconds", None)
        request["patches"] = tuple(request["patches"])
        api_key = os.environ.get("DEEPSEEK_API_KEY")
        config = DeepSeekHarnessConfig(
            **request, base_url=os.environ.get("DEEPSEEK_BASE_URL"), api_key=api_key,
            on_user_question=_answer_question,
        )
        harness = DeepSeekHarness(config)
        last_activity = None

        def notify(notification) -> None:
            nonlocal last_activity
            last_activity = _notify(notification, last_activity)

        try:
            result = harness.run(prompt, on_notification=notify)
        finally:
            harness.close()
        if result.finish_reason == "error":
            _send({"type": "error", "error_type": "provider_failed"})
            return
        response = result.final_response
        if api_key:
            response = response.replace(api_key, "[redacted]")
        _send({"type": "done", "finish_reason": result.finish_reason, "final_response": response})
    except TimeoutError:
        _send({"type": "error", "error_type": "timeout"})
    except Exception:
        _send({"type": "error", "error_type": "local_failed"})


if __name__ == "__main__":
    main()
