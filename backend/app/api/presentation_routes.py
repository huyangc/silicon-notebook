from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import StreamingResponse

from app.api.deps import (
    ask_state_repository,
    get_current_user,
    notebook_access_repository,
    presentation_jobs,
    require_notebook_read,
    require_presentation_access,
    user_can_use_presentations,
    user_error,
)
from app.api.download_headers import attachment_content_disposition, safe_download_name
from app.models.identity import UserProfile
from app.models.presentations import (
    PresentationCatalogResponse,
    PresentationCreateFromAnswerRequest,
    PresentationDetail,
    PresentationFrameworkUpdateRequest,
    PresentationOutlineUpdateRequest,
    PresentationSlideReviseRequest,
    PresentationSummary,
)
from app.services.presentations.jobs import (
    PresentationBusy,
    PresentationConflict,
    PresentationJobs,
    PresentationNotFound,
    PresentationUnavailable,
)

router = APIRouter()
_NOTEBOOK_JOBS = "/notebooks/{notebook_id}/presentations"
_JOB = _NOTEBOOK_JOBS + "/{presentation_id}"
_READ = [Depends(require_notebook_read), Depends(require_presentation_access)]
_PREVIEW_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src data:; sandbox",
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-store",
}
_PPTX_TYPE = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
_READ_BYTES = 1 << 20


def _invalid_framework_error() -> HTTPException:
    return user_error(422, "请检查框架调整的页数、页码、图片引用、视觉风格、论证方式和画幅后重试。")


async def _framework_payload(request: Request) -> PresentationFrameworkUpdateRequest:
    try:
        return PresentationFrameworkUpdateRequest.model_validate_json(await request.body())
    except ValueError:
        raise _invalid_framework_error() from None


_FRAMEWORK_SCHEMA = PresentationFrameworkUpdateRequest.model_json_schema(ref_template="#/components/schemas/{model}")
# The shared outline routes already publish PresentationSlideOutline in components.
_FRAMEWORK_SCHEMA.pop("$defs", None)


def _call(method, *args, **kwargs):
    try:
        return method(*args, **kwargs)
    except PresentationNotFound:
        raise user_error(404, "找不到这份演示文稿，请刷新列表后重试。") from None
    except PresentationBusy:
        raise user_error(
            409, "你已有正在生成的演示文稿达到上限，请等其中一项结束后重试。",
        ) from None
    except PresentationUnavailable:
        raise user_error(503, "暂时无法生成演示文稿，请稍后重试或联系管理员。") from None
    except PresentationConflict as exc:
        if exc.reason == "cannot_retry":
            raise user_error(409, "当前状态无法重新生成，请刷新列表查看最新进度。") from None
        if exc.reason == "slide_not_ready":
            raise user_error(409, "请等演示文稿完成后再调整幻灯片。") from None
        if exc.reason == "no_slide_history":
            raise user_error(409, "这一页没有可撤销的修改。") from None
        if exc.reason == "revert_failed":
            raise user_error(409, "无法恢复上一版，已保留当前幻灯片，请重试或联系管理员。") from None
        raise user_error(409, "这份大纲已无法确认，请刷新演示文稿查看当前进度。") from None


@router.get("/presentations/catalog")
def get_presentation_catalog(
    user: UserProfile = Depends(get_current_user),
    jobs: PresentationJobs = Depends(presentation_jobs),
) -> PresentationCatalogResponse:
    catalog = jobs.catalog()
    if not user_can_use_presentations(user):
        return catalog.model_copy(update={
            "permitted": False, "available": False, "unavailable_reason": "presentation_permission_required",
        })
    return catalog


@router.post(_NOTEBOOK_JOBS + "/from-answer", status_code=202, dependencies=_READ)
def start_presentation(
    notebook_id: str, payload: PresentationCreateFromAnswerRequest,
    user: UserProfile = Depends(get_current_user), jobs: PresentationJobs = Depends(presentation_jobs),
) -> PresentationDetail:
    if not notebook_access_repository().user_owns_answer(payload.answer_id, user.id):
        raise user_error(404, "找不到这条回答，请从当前笔记本的问答记录重新选择。")
    try:
        source = ask_state_repository().answer_memory_source(payload.answer_id)
    except KeyError:
        source = {}
    if source.get("notebook_id") != notebook_id:
        raise user_error(404, "找不到这条回答，请从当前笔记本的问答记录重新选择。")
    try:
        return _call(jobs.start_from_answer, notebook_id=notebook_id, user_id=user.id, answer_source=source, req=payload)
    except ValueError:
        raise user_error(422, "请检查场景、视觉风格、论证方式或大纲页数后重试。") from None


@router.get(_NOTEBOOK_JOBS, dependencies=_READ)
def list_presentations(
    notebook_id: str, answer_id: str = "", user: UserProfile = Depends(get_current_user),
    jobs: PresentationJobs = Depends(presentation_jobs),
) -> list[PresentationSummary]:
    return _call(jobs.list_for_notebook, notebook_id, user.id, answer_id=answer_id)


@router.get(_JOB, dependencies=_READ)
def get_presentation(
    notebook_id: str, presentation_id: str, user: UserProfile = Depends(get_current_user),
    jobs: PresentationJobs = Depends(presentation_jobs),
) -> PresentationDetail:
    return _call(jobs.get, notebook_id, presentation_id, user.id)


@router.post(_JOB + "/confirm-outline", status_code=202, dependencies=_READ)
def confirm_presentation_outline(
    notebook_id: str, presentation_id: str, payload: PresentationOutlineUpdateRequest,
    user: UserProfile = Depends(get_current_user), jobs: PresentationJobs = Depends(presentation_jobs),
) -> PresentationDetail:
    try:
        return _call(jobs.confirm_outline, notebook_id, presentation_id, user.id, payload)
    except ValueError:
        raise user_error(
            422, "请检查页数是否超出上限、页码是否按顺序连续，以及引用图片是否可用。",
        ) from None


@router.post(
    _JOB + "/framework", status_code=202, dependencies=_READ,
    openapi_extra={
        "requestBody": {"required": True, "content": {"application/json": {"schema": _FRAMEWORK_SCHEMA}}},
    },
    responses={422: {
        "description": "Invalid presentation framework",
        "headers": {"X-User-Message": {"schema": {"type": "string", "enum": ["1"]}}},
        "content": {"application/json": {"schema": {
            "type": "object", "required": ["detail"], "properties": {"detail": {"type": "string"}},
        }}},
    }},
)
def update_presentation_framework(
    notebook_id: str, presentation_id: str,
    payload: PresentationFrameworkUpdateRequest = Depends(_framework_payload),
    user: UserProfile = Depends(get_current_user), jobs: PresentationJobs = Depends(presentation_jobs),
) -> PresentationDetail:
    try:
        return _call(jobs.update_framework, notebook_id, presentation_id, user.id, payload)
    except ValueError:
        raise _invalid_framework_error() from None


@router.post(_JOB + "/cancel", dependencies=_READ)
def cancel_presentation(
    notebook_id: str, presentation_id: str, user: UserProfile = Depends(get_current_user),
    jobs: PresentationJobs = Depends(presentation_jobs),
) -> PresentationDetail:
    return _call(jobs.cancel, notebook_id, presentation_id, user.id)


@router.post(_JOB + "/retry", status_code=202, dependencies=_READ)
def retry_presentation(
    notebook_id: str, presentation_id: str, user: UserProfile = Depends(get_current_user),
    jobs: PresentationJobs = Depends(presentation_jobs),
) -> PresentationDetail:
    return _call(jobs.retry, notebook_id, presentation_id, user.id)


@router.post(_JOB + "/slides/{page_number}/revise", status_code=202, dependencies=_READ)
def revise_presentation_slide(
    notebook_id: str, presentation_id: str, page_number: int, payload: PresentationSlideReviseRequest,
    user: UserProfile = Depends(get_current_user), jobs: PresentationJobs = Depends(presentation_jobs),
) -> PresentationDetail:
    return _call(jobs.revise_slide, notebook_id, presentation_id, user.id, page_number, payload)


@router.post(_JOB + "/slides/{page_number}/revert", dependencies=_READ)
def revert_presentation_slide(
    notebook_id: str, presentation_id: str, page_number: int, user: UserProfile = Depends(get_current_user),
    jobs: PresentationJobs = Depends(presentation_jobs),
) -> PresentationDetail:
    return _call(jobs.revert_slide, notebook_id, presentation_id, user.id, page_number)


@router.delete(_JOB, status_code=204, dependencies=_READ, response_class=Response)
def delete_presentation(
    notebook_id: str, presentation_id: str, user: UserProfile = Depends(get_current_user),
    jobs: PresentationJobs = Depends(presentation_jobs),
) -> Response:
    _call(jobs.delete, notebook_id, presentation_id, user.id)
    return Response(status_code=204)


def _file_blocks(handle: BinaryIO) -> Iterator[bytes]:
    with handle:
        while block := handle.read(_READ_BYTES):
            yield block


def _stream_file(path: Path, media_type: str, headers: dict[str, str]) -> StreamingResponse:
    try:
        handle = path.open("rb")
    except FileNotFoundError:
        raise user_error(404, "找不到这份演示文稿的文件，请刷新列表后重试。") from None
    return StreamingResponse(
        _file_blocks(handle), media_type=media_type,
        headers={**headers, "Content-Length": str(os.fstat(handle.fileno()).st_size)},
    )


@router.get(
    _JOB + "/slides/{page_number}/preview", dependencies=_READ, response_class=StreamingResponse,
    responses={200: {"content": {"image/svg+xml": {}}}},
)
def preview_presentation_slide(
    notebook_id: str, presentation_id: str, page_number: int, user: UserProfile = Depends(get_current_user),
    jobs: PresentationJobs = Depends(presentation_jobs),
) -> StreamingResponse:
    path = _call(jobs.slide_preview_path, notebook_id, presentation_id, user.id, page_number)
    return _stream_file(path, "image/svg+xml", _PREVIEW_HEADERS)


@router.get(
    _JOB + "/download", dependencies=_READ, response_class=StreamingResponse,
    responses={200: {"content": {_PPTX_TYPE: {}}}},
)
def download_presentation(
    notebook_id: str, presentation_id: str, user: UserProfile = Depends(get_current_user),
    jobs: PresentationJobs = Depends(presentation_jobs),
) -> StreamingResponse:
    path, filename = _call(jobs.pptx_download_info, notebook_id, presentation_id, user.id)
    stem = safe_download_name(filename.removesuffix(".pptx"), fallback="presentation")
    return _stream_file(path, _PPTX_TYPE, {
        "Content-Disposition": attachment_content_disposition(f"{stem}.pptx", fallback="presentation.pptx"),
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "no-store",
    })
