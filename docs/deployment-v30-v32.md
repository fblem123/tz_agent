# v30 与 v32 部署和运行说明

本文对应 Git 标签 `v30` 和 `v32`。生产操作优先使用不可变镜像摘要和固定提交号，禁止直接使用工作区构建结果。

## 1. 版本选择

| 版本 | 适用场景 | 行情读取 | 运行组成 |
|---|---|---|---|
| v30 | 旧生产回退 | legacy，后端直接使用旧行情适配 | FastAPI、React/Nginx、PostgreSQL 或 SQLite |
| v32 | 当前生产版本 | service，后端通过私有网络访问行情服务 | FastAPI、React/Nginx、行情 API、Celery worker、Celery Beat、Redis、PostgreSQL |

v30 和 v32 标签保持原提交。部署前记录 `git rev-parse v30`、`git rev-parse v32`、镜像 ID 或仓库 digest、Compose 文件和 Caddy 配置路径。

## 2. 通用准备

需要 Docker Engine、Docker Compose v2、Git 和 Bash。生产凭据使用宿主机受限目录中的文件，密码文件权限建议为 `0644`，父目录权限为 `0700`，容器通过 Compose secrets 读取。

```bash
git fetch --tags origin
git rev-parse v30
git rev-parse v32
docker compose version
```

生产环境至少准备以下文件，不要把内容写入 Git 或命令行参数。

```text
/etc/tzagent/postgres/app.password
/etc/tzagent/postgres/admin.password
/etc/tzagent/postgres/market.password
/etc/tzagent/market/internal-token
```

## 3. v30 本地运行

v30 的开发运行使用后端和前端两个服务。先切换到固定版本，再安装依赖。

```bash
git checkout v30
python3 -m venv .venv
.venv/bin/python -m pip install -r backend/requirements.txt
npm --prefix frontend ci
```

启动后端和前端。

```bash
.venv/bin/uvicorn main:app --app-dir backend --host 127.0.0.1 --port 8000 --no-access-log
npm --prefix frontend run dev -- --host 127.0.0.1 --port 5173
```

本地访问 `http://127.0.0.1:5173`，接口健康检查使用：

```bash
curl -fsS http://127.0.0.1:8000/health
curl -fsS http://127.0.0.1:8000/ready
```

使用 v30 Docker Compose 时，在项目根目录执行：

```bash
git checkout v30
docker compose config --quiet
docker compose up -d --build --wait
curl -fsS http://127.0.0.1:8000/health
curl -fsS http://127.0.0.1:8000/ready
```

v30 回退时恢复对应的 API、Web 镜像和 Caddy 配置，确认 API 的 `MARKET_READ_MODE=legacy`，再重新加载 Caddy。回退后检查登录、持仓、收益和交易接口。

## 4. v32 行情服务运行

v32 后端保留原业务 API，行情采集和查询由独立服务承担。后端只通过 `compose.market-client.yml` 接入行情服务，行情服务不读取用户交易明细。

先创建共同私网。网络名称必须与两个 Compose 文件中的 `MARKET_API_NETWORK` 相同，不能依赖手工临时连接。

```bash
export MARKET_API_NETWORK=tzagent-market-api
docker network inspect "$MARKET_API_NETWORK" >/dev/null 2>&1 || docker network create "$MARKET_API_NETWORK"
```

设置生产变量。示例中的镜像值应替换为已经核验过的本地镜像 ID 或仓库 digest。

```bash
export MARKET_SERVICE_IMAGE='registry.example/tzagent-market@sha256:...'
export BACKEND_IMAGE='registry.example/tzagent-api@sha256:...'
export MARKET_INTERNAL_TOKEN_FILE=/etc/tzagent/market/internal-token
export TZAGENT_MARKET_POSTGRES_PASSWORD_FILE=/etc/tzagent/postgres/market.password
export MARKET_POSTGRES_HOST=postgres
export MARKET_STOCK_REFRESH_SECONDS=60
```

确认行情数据库已创建 `market` schema 和 `tzagent_market` 角色，并让该角色只拥有行情表权限。PostgreSQL 备份和迁移完成后启动行情栈。

```bash
git checkout v32
docker compose -p tzagent-market-v1 -f compose.market.yml config --quiet
docker compose -p tzagent-market-v1 -f compose.market.yml up -d --wait
```

确认行情 API、worker、Beat、Redis 和私网状态。

```bash
docker compose -p tzagent-market-v1 -f compose.market.yml ps
docker compose -p tzagent-market-v1 -f compose.market.yml logs --tail=100 market-service market-worker market-beat
```

再启动候选或生产后端接入。后端 Compose 应设置：

```text
MARKET_SERVICE_URL=http://market-service:8100
MARKET_READ_MODE=service
MARKET_INTERNAL_TOKEN_FILE=/run/secrets/market_internal_token
MARKET_API_NETWORK=tzagent-market-api
```

使用 `compose.market-client.yml` 接入后端：

```bash
docker compose -p tzagent-api-v32 -f docker-compose.yml -f compose.market-client.yml config --quiet
docker compose -p tzagent-api-v32 -f docker-compose.yml -f compose.market-client.yml up -d --wait
```

容器内探测行情服务和接口。内部接口需要 Bearer token，不要从公网暴露 8100 端口。

```bash
docker compose -p tzagent-api-v32 exec backend \
  python -c 'from urllib.request import urlopen; urlopen("http://market-service:8100/health", timeout=5).close()'
```

业务验证至少包含登录、持仓、股票收益依据、不同净值日期基金收益、刷新、买卖、幂等重试和已同步交易撤销。行情不可用时，交易写入和撤销仍应满足事务和幂等要求，估值明确显示缺失或不可用。

## 5. v32 测试入口

在固定提交的干净目录执行依赖安装和回归：

```bash
python3 -m venv .venv-review
.venv-review/bin/python -m pip install -r backend/requirements.txt
PYTHON_BIN="$PWD/.venv-review/bin/python" bash tests/regression/run.sh
```

行情服务测试使用 collector 依赖：

```bash
.venv-review/bin/python -m pip install -r collector/requirements.txt
PYTHONPATH=collector:collector/backend:backend:. \
  .venv-review/bin/python -m unittest collector.market_service.test_market_data -v
```

完整 Docker 链路需要先提供行情镜像和 secret 文件变量，再运行：

```bash
bash tests/regression/run_market.sh
bash tests/regression/run_acceptance.sh
```

测试结果应关联到完整提交号、镜像标识、接口契约版本和读取模式。缺依赖、缺凭据或超时的测试记录为未运行或未完成。

## 6. 回退

行情接入异常但后端正常时，把后端读取模式切回已经验证的 `legacy`，保留行情栈供诊断。切换后重建或重启后端，并确认没有 service 模式下的旧路径兜底。

后端本身异常时，停止候选 API，恢复 v30 API 镜像、v30 配置和对应 Caddy 路由。数据库回退前确认 v30 能兼容已执行的迁移（可在迁移后的测试库或只读恢复副本上执行 `V30_COMPAT_PG_URL='postgresql+psycopg://...' python tests/regression/v30_compat.py` 验证 v30 启动与读取兼容；注意若 v32 已对当日同步交易执行过撤销，回退到不识别 `trade_ledger_events` 的 v30 后，该标的当日收益会安全显示为暂缺而非伪造数值）。回退完成后检查：

```bash
curl -fsS https://your-domain/health
curl -fsS https://your-domain/ready
docker ps
docker logs --since=10m <api-container>
```

回退触发条件包括健康探测持续失败、行情 unavailable 明显上升、错误率持续异常或发现持仓、成本、收益账目不一致。每次切换记录操作时间、操作人、版本、镜像标识、配置路径、备份位置和验收结果。
