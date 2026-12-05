# MCP 只读持仓查询

在网站登录个人工作台，进入「AI小助手」→「MCP 访问」→「生成令牌」。令牌一小时有效，按签发用户的工作台绑定。MCP 客户端可看到工具返回的持仓摘要，请选择你信任的客户端。无需配置站点的模型供应商。

使用独立的 Python 虚拟环境安装 MCP SDK，避免影响站点后端依赖。

```bash
python3 -m venv .venv-mcp
.venv-mcp/bin/pip install -r integrations/mcp/requirements.txt
```

在客户端新增一个 stdio MCP 服务，命令为该环境中的 Python 绝对路径，唯一参数为 `integrations/mcp/server.py` 的绝对路径。用客户端的秘密管理功能向进程传递 `TZAGENT_MCP_TOKEN`。默认站点为 `https://agentzc.online`。自部署时设置 `TZAGENT_URL` 为受信的 HTTPS 站点源地址。

| 工具 | 作用 |
| --- | --- |
| `portfolio_top_weights` | 返回当前仓位前 1–20 项，默认 5 项 |
| `portfolio_missing_quotes` | 列出行情缺失或过旧的持仓 |
| `portfolio_industry_summary` | 按已配置的行业汇总仓位，缺少分类时归入未分类 |

本地进程通过 HTTPS 请求一个专用只读接口。该接口不接收账号 ID、SQL、脚本或写入指令。网站退出登录后，已签发的 MCP 令牌会在原到期时间失效。

运行下列命令可验证 stdio 协商、工具发现、三种查询和输入边界。

```bash
.venv-mcp/bin/python tests/regression/mcp_stdio.py
```

MCP 传输和工具注册基于 [MCP Python SDK v1.29](https://pypi.org/project/mcp/1.29.0/)。
