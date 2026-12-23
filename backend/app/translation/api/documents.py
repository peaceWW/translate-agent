from __future__ import annotations

from typing import Optional, Literal
from functools import lru_cache
import re
import asyncio
import fitz

from fastapi import APIRouter, File, HTTPException, UploadFile, Query, Depends, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

from app.translation.agents.orchestrator import document_agent
from app.translation.application.documents import DocumentApplication
from app.system.blocking import run_blocking
from app.translation.services.document_state import RUNNING
from app.translation.services.pdf_runtime import run_pdf, serialized_pdf
from app.translation.services.task_repository import DocumentBusy
from app.translation.services.pdf_composer import LAYOUT_VERSION
from app.translation.schemas import ChatRequest, TranslateRequest

from app.system.auth.dependencies import current_user
from app.system.auth.provider import ownership_enforced
from app.translation.api.access import document_access, require_owner
from app.system.db.database import engine
from app.translation.services.user_documents import UserDocumentsRepository
from app.system.model.config import load_model_config
router = APIRouter(prefix="/api/documents", tags=["documents"], dependencies=[Depends(document_access)])


@router.post("/upload")
async def upload_document(request: Request, file: UploadFile = File(...)):
    if not file.filename or not file.filename.lower().endswith(".pdf"):
        raise HTTPException(400, "仅支持 PDF 文件")
    content = await file.read()
    if len(content) > 100 * 1024 * 1024:
        raise HTTPException(400, "文件不能超过 100MB")
    try:
        use_case = DocumentApplication(document_agent, lambda: UserDocumentsRepository(engine))
        return await use_case.upload(file.filename, content, current_user(request)['id'])
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc



@router.get("")
async def list_documents(request: Request):
    # Single-machine mode shows every document; account isolation only applies to login modes.
    if not ownership_enforced():
        return document_agent.list_docs()
    ids = await run_blocking(UserDocumentsRepository(engine).document_ids, current_user(request)['id'])
    return [m for m in document_agent.list_docs() if m.doc_id in ids]


@router.get("/{doc_id}")
async def get_document(doc_id: str):
    meta = document_agent.get_meta(doc_id)
    if not meta:
        raise HTTPException(404, "文档不存在")
    result = await run_blocking(document_agent.get_result, doc_id)
    return {"meta": meta, "result": result}


@router.delete("/{doc_id}")
async def delete_document(doc_id: str):
    meta = document_agent.get_meta(doc_id)
    if not meta:
        raise HTTPException(404, "文档不存在")
    if meta.status in RUNNING:
        raise HTTPException(409, '翻译正在运行，请完成后删除')
    await DocumentApplication(document_agent, lambda: UserDocumentsRepository(engine)).delete(doc_id)
    return {"ok": True, "doc_id": doc_id}


@router.get("/{doc_id}/progress")
async def get_progress(doc_id: str):
    meta = document_agent.get_meta(doc_id)
    if not meta:
        raise HTTPException(404, "文档不存在")
    revision = document_agent.result_revision(doc_id)
    return {"meta": meta, "revision": f"{meta.translation_run_id}:{meta.status}:{revision}"}


@router.post("/{doc_id}/translate")
async def translate_document(doc_id: str, req: TranslateRequest, request: Request):
    meta = document_agent.get_meta(doc_id)
    if not meta:
        raise HTTPException(404, "文档不存在")

    if meta.status in RUNNING:
        raise HTTPException(409, "该文档正在翻译，请等待完成")
    user_id = current_user(request)['id']
    config = (await run_blocking(load_model_config)).model_copy(deep=True)
    config.protected_terms = await run_blocking(UserDocumentsRepository(engine).term_snapshot, user_id)

    try:
        agent = document_agent.resolve() if hasattr(document_agent, "resolve") else document_agent
        run_id = await DocumentApplication(agent, lambda: UserDocumentsRepository(engine)).start(doc_id, req, config)
    except DocumentBusy:
        raise
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    async def _run() -> None:
        try:
            await agent.run_translation(doc_id, req, config, run_id)
        except Exception:
            # The agent records failure while preserving already-published pages.
            pass

    # A real task handle (not BackgroundTasks) so POST /cancel can stop it.
    agent.track_task(asyncio.create_task(_run()))
    return meta


@router.post("/{doc_id}/cancel")
async def cancel_translation(doc_id: str):
    if not document_agent.get_meta(doc_id):
        raise HTTPException(404, "文档不存在")
    try:
        return await run_blocking(document_agent.stop_translation, doc_id)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/{doc_id}/upload-translated")
async def upload_translated(doc_id: str):
    if not document_agent.get_meta(doc_id):
        raise HTTPException(404, "文档不存在")
    try:
        return await document_agent.upload_translated_async(doc_id)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/{doc_id}/layout")
async def get_layout(doc_id: str):
    if not document_agent.get_meta(doc_id):
        raise HTTPException(404, "文档不存在")
    return await run_blocking(document_agent.get_layout, doc_id)


@router.get("/{doc_id}/result")
async def get_result(doc_id: str):
    meta = document_agent.get_meta(doc_id)
    if not meta:
        raise HTTPException(404, "文档不存在")
    result = await run_blocking(document_agent.get_result, doc_id)
    if not result:
        return {"status": meta.status, "progress": meta.progress, "message": meta.message}
    return result


@router.get("/{doc_id}/translated.pdf")
async def download_translated(doc_id: str):
    """Download the finished translation; the router guard already checked ownership."""
    meta = document_agent.get_meta(doc_id)
    if not meta or meta.status != "completed" or not meta.output_ready:
        raise HTTPException(404, "当前任务的译文 PDF 尚未生成")
    path = document_agent.output_pdf_path(doc_id)
    if document_agent.object_files.enabled:
        path = await run_blocking(document_agent.object_files.materialize, doc_id, path, 'translated')
    if not path.exists():
        raise HTTPException(404, "译文 PDF 尚未生成")
    original = re.split(r'[/\\]', meta.filename)[-1]
    stem = re.sub(r'\.pdf$', '', original, flags=re.IGNORECASE)
    stem = re.sub(r'[\x00-\x1f\x7f]', '', stem).strip() or 'document'
    return FileResponse(path, media_type="application/pdf", filename=f"{stem}_chinese.pdf")


class RetranslateBody(BaseModel):
    manual_text: Optional[str] = None
    source_lang: str = "en"
    target_lang: str = "zh"


@router.post("/{doc_id}/blocks/{source_id}/retranslate")
async def retranslate_block(doc_id: str, source_id: str, body: RetranslateBody, request: Request):
    tb = await document_agent.retranslate_block(
        doc_id,
        source_id,
        source_lang=body.source_lang,
        target_lang=body.target_lang,
        manual_text=body.manual_text,
        config=await run_blocking(load_model_config),
    )
    if not tb:
        raise HTTPException(404, "块不存在或尚未翻译")
    return tb


@router.post("/chat")
async def chat(req: ChatRequest, request: Request):
    if ownership_enforced():
        await run_blocking(require_owner, current_user(request)['id'], req.doc_id)
    if not document_agent.get_meta(req.doc_id):
        raise HTTPException(404, "文档不存在")
    return await document_agent.chat(req, config=await run_blocking(load_model_config))


@router.post("/{doc_id}/rebuild-layout")
async def rebuild_layout(doc_id: str):
    meta = document_agent.get_meta(doc_id)
    if not meta:
        raise HTTPException(404, "文档不存在")
    if meta.status != "completed" and not (
        meta.status == "failed" and meta.translated_pages and document_agent.get_result(doc_id)
    ):
        raise HTTPException(409, "请等待翻译完成后再重排")
    try:
        async with document_agent.operation():
            return await run_pdf(document_agent.rebuild_layout, doc_id)
    except DocumentBusy:
        raise
    except ValueError as exc:
        raise HTTPException(422, f"重排未通过检查：{exc}") from exc



@lru_cache(maxsize=24)
@serialized_pdf
def _render_page(path: str, modified: int, page_number: int, scale: float) -> bytes:
    with fitz.open(path) as doc:
        if page_number < 1 or page_number > len(doc):
            raise HTTPException(404, "页码不存在")
        return doc[page_number - 1].get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False).tobytes("png")


@router.get("/{doc_id}/pages/{page_number}.png")
async def preview_page(doc_id: str, page_number: int, kind: Literal["source", "target"] = "source",
                 scale: float = Query(default=1.6, ge=1, le=3), run_id: str | None = None):
    meta = document_agent.get_meta(doc_id)
    if not meta:
        raise HTTPException(404, "文档不存在")
    if page_number < 1 or page_number > meta.page_count:
        raise HTTPException(404, "页码不存在")
    render_number = page_number
    if kind == "source":
        path = document_agent.source_pdf_path(doc_id)
    else:
        if run_id and run_id != meta.translation_run_id:
            raise HTTPException(409, "翻译任务已更新，请刷新页面")
        if page_number not in meta.translated_pages and page_number not in (meta.selected_pages or []):
            path = document_agent.source_pdf_path(doc_id)
        elif meta.status == "completed" and meta.output_ready:
            path = document_agent.output_pdf_path(doc_id)
            if document_agent.object_files.enabled:
                path = await run_blocking(document_agent.object_files.materialize, doc_id, path, 'translated')
        elif meta.translation_run_id and page_number in meta.translated_pages:
            path = document_agent.page_pdf_path(doc_id, page_number)
            render_number = 1
        elif page_number not in (meta.selected_pages or []):
            path = document_agent.source_pdf_path(doc_id)
        else:
            raise HTTPException(404, "该页译文尚未生成")
    if not path.exists():
        raise HTTPException(404, "PDF 不存在")
    content = await run_pdf(_render_page, str(path), path.stat().st_mtime_ns, render_number, scale)
    return Response(content, media_type="image/png", headers={"Cache-Control": "no-cache"})
