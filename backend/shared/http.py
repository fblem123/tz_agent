import asyncio

from fastapi import HTTPException, Request
from pydantic import ValidationError
from starlette.requests import ClientDisconnect


async def read_json_body(request: Request, schema, *, max_bytes: int):
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise HTTPException(415, "请使用 application/json。")
    try:
        async with asyncio.timeout(5):
            body = bytearray()
            async for chunk in request.stream():
                if len(body) + len(chunk) > max_bytes:
                    raise HTTPException(413, "请求内容过长。")
                body.extend(chunk)
    except ClientDisconnect:
        raise HTTPException(499, "客户端已断开。") from None
    except TimeoutError:
        raise HTTPException(408, "读取请求超时。") from None
    try:
        return schema.model_validate_json(body)
    except ValidationError:
        raise HTTPException(422, "请求字段无效或超出长度限制。") from None
