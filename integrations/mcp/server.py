"""Local stdio MCP adapter for the account-scoped 智仓 API."""
import os
from typing import Annotated, Any
from urllib.parse import urlsplit

import httpx
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field

mcp = FastMCP("智仓 Pro", log_level="WARNING")
READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True)


async def query(operation, limit=5):
    base = os.getenv("TZAGENT_URL", "https://agentzc.online").rstrip("/")
    token = os.getenv("TZAGENT_MCP_TOKEN", "")
    target = urlsplit(base)
    if not token:
        raise ValueError("请在工作台生成 MCP 令牌，并通过环境变量 TZAGENT_MCP_TOKEN 提供。")
    if (not target.hostname or target.username or target.password or target.path or target.query or target.fragment
        or not (target.scheme == "https" or
                (target.scheme == "http" and target.hostname in {"127.0.0.1", "::1", "localhost"}))):
        raise ValueError("TZAGENT_URL 必须是可信的 HTTPS 站点地址。")
    try:
        async with httpx.AsyncClient(base_url=base, timeout=18, follow_redirects=False, trust_env=False) as client:
            response = await client.get("/mcp/portfolio", headers={"Authorization": f"Bearer {token}"},
                                        params={"operation": operation, "limit": limit})
    except httpx.RequestError:
        raise RuntimeError("无法连接工作台。") from None
    if response.status_code == 401:
        raise RuntimeError("MCP 令牌无效或已过期，请重新生成。")
    if response.status_code != 200:
        raise RuntimeError(f"工作台查询失败（HTTP {response.status_code}）。")
    return response.json()


@mcp.tool(annotations=READ_ONLY, structured_output=True)
async def portfolio_top_weights(limit: Annotated[int, Field(ge=1, le=20)] = 5) -> dict[str, Any]:
    """按当前工作台的可估值仓位占比降序列出持仓。"""
    return await query("top_weights", limit)


@mcp.tool(annotations=READ_ONLY, structured_output=True)
async def portfolio_missing_quotes() -> dict[str, Any]:
    """列出当前工作台中行情缺失或过旧的持仓。"""
    return await query("missing_quotes")


@mcp.tool(annotations=READ_ONLY, structured_output=True)
async def portfolio_industry_summary() -> dict[str, Any]:
    """按已配置的行业汇总当前工作台的仓位，包含未分类。"""
    return await query("industry_summary")


if __name__ == "__main__":
    mcp.run(transport="stdio")
