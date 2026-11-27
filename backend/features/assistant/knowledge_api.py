"""Read and manage the signed-in workspace's assistant documents."""
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from starlette.concurrency import run_in_threadpool

from features.assistant.api import owner_dependency
from shared.http import read_json_body
from features.assistant import knowledge, knowledge_repository as repository

router = APIRouter(prefix="/api/assistant/documents", tags=["assistant"],
                   dependencies=[Depends(owner_dependency)])
MAX_BODY_BYTES = 400_000


class DocumentInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
    filename: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
    content: str = Field(min_length=1, max_length=knowledge.MAX_DOCUMENT_CHARS)


@router.get("")
def documents(response: Response):
    response.headers["Cache-Control"] = "no-store"
    return repository.list_documents()


@router.get("/{document_id}")
def document(document_id: UUID, response: Response):
    response.headers["Cache-Control"] = "no-store"
    try:
        return repository.get_document(str(document_id))
    except repository.DocumentNotFound:
        raise HTTPException(404, "未找到此资料。") from None


async def _save(request, response, document_id=None):
    body = await read_json_body(request, DocumentInput, max_bytes=MAX_BODY_BYTES)
    if (not body.filename.lower().endswith((".txt", ".md", ".markdown"))
            or "/" in body.filename or "\\" in body.filename):
        raise HTTPException(422, "请使用 .txt、.md 或 .markdown 文件名。")
    if any("\x00" in field for field in (body.title, body.filename, body.content)):
        raise HTTPException(422, "资料包含无效字符。")
    content = body.content.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    response.headers["Cache-Control"] = "no-store"
    try:
        return await run_in_threadpool(knowledge.save_document, body.title, body.filename, content, document_id)
    except repository.DocumentNotFound:
        raise HTTPException(404, "未找到此资料。") from None
    except repository.DuplicateDocument:
        raise HTTPException(409, "同一内容已导入到资料库。") from None
    except ValueError:
        raise HTTPException(422, "资料需要包含有效正文。") from None


@router.post("", status_code=201)
async def create_document(request: Request, response: Response):
    return await _save(request, response)


@router.put("/{document_id}")
async def update_document(document_id: UUID, request: Request, response: Response):
    return await _save(request, response, str(document_id))


@router.delete("/{document_id}", status_code=204)
def remove_document(document_id: UUID):
    try:
        repository.delete_document(str(document_id))
    except repository.DocumentNotFound:
        raise HTTPException(404, "未找到此资料。") from None
    return Response(status_code=204, headers={"Cache-Control": "no-store"})
