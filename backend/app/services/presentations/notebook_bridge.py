from __future__ import annotations

import hmac
import json
import secrets
import socket
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from contextvars import copy_context
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
from time import monotonic

from PIL import Image

from app.core.llm_logging import private_model_interaction
from app.services.knowhow.assets import AssetService

from .catalog import DEFAULT_RETRIEVAL_LEVEL, retrieval_budget_for
from .engine import PresentationGenerationError, copy_verified_raster, notebook_raster
from .materials import citation_identity, evidence_citation

MAX_NOTEBOOK_SEARCHES_PER_RUN, MAX_NOTEBOOK_IMAGE_FETCHES_PER_RUN = retrieval_budget_for(DEFAULT_RETRIEVAL_LEVEL)
MAX_QUERY_CHARS = 300
_MAX_REQUEST_BYTES = 16_384
_POLL_SECONDS = 0.2
_REQUEST_TIMEOUT_SECONDS = 2


def _error(code: str) -> dict:
    return {"ok": False, "error": code}


def _emit_notebook_activity(callback: Callable[[str], None] | None, *, message: str) -> None:
    if callback is not None:
        callback(message)


class NotebookRetrievalBridge:
    def __init__(
        self, *, notebook_id: str, user_id: str, workspace_images_dir: Path,
        project_images_dir: Path | None = None, evidence_retriever, sources, source_files,
        asset_reader, cancel_event: Event, on_activity: Callable[[str], None] | None = None,
        max_searches: int = MAX_NOTEBOOK_SEARCHES_PER_RUN, max_images: int = MAX_NOTEBOOK_IMAGE_FETCHES_PER_RUN,
        can_read_notebook: Callable[[str, str], bool] | None = None,
        suspend_model_slot: Callable[[], AbstractContextManager[None]] | None = None,
    ):
        self._notebook_id = notebook_id
        self._user_id = user_id
        self._workspace_images = workspace_images_dir
        self._project_images = project_images_dir
        self._retrieve = evidence_retriever
        self._can_read_notebook = can_read_notebook
        self.suspend_model_slot = suspend_model_slot or nullcontext
        self._sources = sources
        self._source_files = source_files
        self._asset_reader = asset_reader
        self._cancel = cancel_event
        self._activity = on_activity
        self._max_searches = max_searches
        self._max_images = max_images
        self._closed = Event()
        self._lock = Lock()
        self._search_count = 0
        self._image_count = 0
        self._citations: dict[tuple, dict] = {}
        self._images: dict[str, tuple[dict, Path]] = {}
        self.token = secrets.token_urlsafe(24)

    @property
    def budget(self) -> tuple[int, int]:
        return self._max_searches, self._max_images

    @property
    def remaining_budget(self) -> tuple[int, int]:
        with self._lock:
            return max(0, self._max_searches - self._search_count), max(0, self._max_images - self._image_count)

    @property
    def retrieved_citations(self) -> list[dict]:
        with self._lock:
            return list(self._citations.values())

    @property
    def fetched_images(self) -> list[dict]:
        with self._lock:
            return [image for image, _ in self._images.values()]

    def __enter__(self) -> NotebookRetrievalBridge:
        self._temporary = TemporaryDirectory(dir="/tmp", prefix="sn-ppt-")
        directory = Path(self._temporary.name)
        self.socket_path = directory / "bridge.sock"
        self._listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            directory.chmod(0o700)
            self._listener.bind(str(self.socket_path))
            self.socket_path.chmod(0o600)
            self._listener.listen()
            self._listener.settimeout(_POLL_SECONDS)
            context = copy_context()
            self._thread = Thread(target=context.run, args=(self._serve,), name="ppt-notebook-bridge")
            self._thread.start()
        except BaseException:
            self._listener.close()
            self._temporary.cleanup()
            raise
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def close(self) -> None:
        self._closed.set()
        self._listener.close()
        self._thread.join()
        self._temporary.cleanup()

    def _stopped(self) -> bool:
        return self._closed.is_set() or self._cancel.is_set()

    def _has_notebook_access(self) -> bool:
        return self._can_read_notebook is None or self._can_read_notebook(self._notebook_id, self._user_id)

    def _read_request(self, connection: socket.socket) -> bytes:
        deadline = monotonic() + _REQUEST_TIMEOUT_SECONDS
        line = bytearray()
        while not self._stopped() and len(line) <= _MAX_REQUEST_BYTES:
            remaining = deadline - monotonic()
            if remaining <= 0:
                break
            connection.settimeout(min(remaining, _POLL_SECONDS))
            try:
                chunk = connection.recv(_MAX_REQUEST_BYTES + 1 - len(line))
            except TimeoutError:
                continue
            if not chunk:
                break
            before, newline, _ = chunk.partition(b"\n")
            line.extend(before)
            if newline:
                return bytes(line) + newline
        return b""

    def _serve(self) -> None:
        while not self._stopped():
            try:
                connection, _ = self._listener.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            with connection:
                try:
                    response = self._respond(self._read_request(connection))
                    connection.settimeout(_REQUEST_TIMEOUT_SECONDS)
                    connection.sendall(json.dumps(response).encode("utf-8") + b"\n")
                except OSError:
                    continue

    def _respond(self, line: bytes) -> dict:
        if len(line) > _MAX_REQUEST_BYTES or not line.endswith(b"\n"):
            return _error("invalid_request")
        try:
            request = json.loads(line)
        except (ValueError, RecursionError):
            return _error("invalid_request")
        if not isinstance(request, dict):
            return _error("invalid_request")
        token = request.get("token")
        if not isinstance(token, str) or not token.isascii() or not hmac.compare_digest(token, self.token):
            return _error("unauthorized")
        if self._stopped():
            return _error("cancelled")
        try:
            if request.get("action") == "search":
                return self._search(request.get("query"))
            if request.get("action") == "fetch_image":
                return self._fetch_image(request.get("asset_id"))
            return _error("unknown_action")
        except Exception:
            return _error("cancelled" if self._stopped() else "notebook_request_failed")

    def _search(self, query: object) -> dict:
        if not isinstance(query, str) or not query.strip():
            return _error("invalid_query")
        if len(query) > MAX_QUERY_CHARS:
            return _error("query_too_long")
        if self._search_count >= self._max_searches:
            return _error("search_budget_exceeded")
        self._search_count += 1
        _emit_notebook_activity(self._activity, message="正在检索当前笔记本补充资料")
        if not self._has_notebook_access():
            return _error("access_denied")
        try:
            with self.suspend_model_slot(), private_model_interaction():
                evidence = self._retrieve(
                    self._notebook_id, query.strip(), user_id=self._user_id, cancel_event=self._cancel,
                )
        except PresentationGenerationError as error:
            if error.code == "access_denied":
                return _error(error.code)
            raise
        if self._stopped():
            return _error("cancelled")

        anchored = [(item.anchor, citation) for item in evidence.items
                    if (citation := evidence_citation(item, self._notebook_id)) is not None]
        image_rows = {}
        for element_id, raw in self._sources.image_asset_rows([
            anchor.element_id for anchor, _ in anchored if anchor.element_id
        ]):
            try:
                metadata = json.loads(raw) if isinstance(raw, str) else raw
            except ValueError:
                continue
            if isinstance(metadata, dict) and isinstance(metadata.get("asset_id"), str):
                image_rows[element_id] = metadata
        items = []
        for anchor, citation in anchored:
            images = {image.asset_id: image.caption for image in anchor.images if image.asset_id}
            if metadata := image_rows.get(anchor.element_id):
                caption = metadata.get("caption") or metadata.get("description")
                images.setdefault(metadata["asset_id"], caption if isinstance(caption, str) else "")
            items.append({
                **{field: citation[field] for field in ("label", "source_file_name", "location_label", "quoted_span")},
                "images": [{"asset_id": asset_id, "caption": caption} for asset_id, caption in images.items()],
            })
        with self._lock:
            for _, citation in anchored:
                self._citations.setdefault(citation_identity(citation), citation)
        return {"ok": True, "remaining_searches": self._max_searches - self._search_count, "items": items}

    def _image_directories(self) -> list[Path]:
        if self._project_images is not None:
            return [self._project_images]
        return [
            project / "images" for project in self._workspace_images.parent.glob("presentation_*")
            if not project.is_symlink() and (project / "images").is_dir()
        ]

    @staticmethod
    def _check_image_directory(directory: Path) -> None:
        if directory.is_symlink() or directory.parent.is_symlink():
            raise ValueError
        directory.mkdir(exist_ok=True)

    def _write_image(self, source: Path, target: Path) -> tuple[int, int]:
        self._check_image_directory(target.parent)
        with TemporaryDirectory(dir=target.parent) as temporary:
            pending = Path(temporary) / target.name
            size = copy_verified_raster(source, pending)
            pending.replace(target)
        return size

    def mirror_to(self, directory: Path) -> bool:
        copied = False
        with self._lock:
            images = list(self._images.values())
        for image, source in images:
            target = directory / image["filename"]
            if target.is_symlink() or not target.is_file():
                self._write_image(source, target)
                copied = True
        return copied

    def _fetch_image(self, asset_id: object) -> dict:
        if not isinstance(asset_id, str) or not asset_id.strip():
            return _error("invalid_asset_id")
        if self._image_count >= self._max_images:
            return _error("image_budget_exceeded")
        self._image_count += 1
        _emit_notebook_activity(self._activity, message="正在获取当前笔记本原图")
        if not self._has_notebook_access():
            return _error("access_denied")
        directories = self._image_directories()
        cached = self._images.get(asset_id)
        if cached is None:
            row = self._asset_reader(asset_id)
            if not row or row.get("notebook_id") != self._notebook_id or not row.get("source_id"):
                return _error("image_not_found")
            source = notebook_raster(
                AssetService(self._source_files).path_for(row), self._source_files.storage_dir, self._notebook_id,
            )
            if source is None:
                return _error("image_not_found")
            self._check_image_directory(self._workspace_images)
            index = 1
            occupied = {
                path.stem for directory in [self._workspace_images, *directories] for path in directory.glob("image_*")
            }
            while f"image_{index}" in occupied:
                index += 1
            name = f"image_{index}{source.suffix.lower()}"
            if not self._has_notebook_access():
                return _error("access_denied")
            try:
                width, height = self._write_image(source, self._workspace_images / name)
            except (OSError, SyntaxError, Image.DecompressionBombError):
                return _error("invalid_image")
            image = {"filename": name, "width": width, "height": height, "asset_id": asset_id}
            with self._lock:
                self._images[asset_id] = (image, source)
        else:
            image, source = cached
        name = image["filename"]
        for directory in directories:
            if not directory.is_symlink() and directory != self._workspace_images:
                if not self._has_notebook_access():
                    return _error("access_denied")
                self._write_image(source, directory / name)
        return {
            "ok": True, "filename": name, "width": image["width"], "height": image["height"],
            "svg_href": f"../images/{name}", "remaining_images": self._max_images - self._image_count,
        }
