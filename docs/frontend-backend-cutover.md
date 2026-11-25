# 域名前端与账本后端切换

新版后端可以继续使用已有的 PostgreSQL 多账户账本。当前域名客户端按原默认账户（账户 1）运行。`scripts/prepare_account_ledger.sql` 在同一数据库中新建兼容视图，交易和持仓继续读写原表。视图只公开账户 1，并拒绝写入其他账户。旧幂等表保留，新接口使用单独的请求记录表。首次切换发现旧幂等表已有请求记录时会中止，须先核对可重放请求。

## 更新与回滚

1. 用 `pg_dump -Fc` 导出生产账本，校验 SHA-256，在隔离 PostgreSQL 恢复并运行交易回归。备份需保存在权限受限的目录。
2. 以现有 PostgreSQL 表所有者执行 `scripts/prepare_account_ledger.sql`。新后端的 `DATABASE_URL` 指向相同数据库，并设置 `options=-csearch_path%3Dfrontend_ledger%2Cpublic`。凭据放入权限受限的服务环境文件。不要把生产环境文件用于测试。
3. 在现有私有 Docker 网络启动新版后端，不发布端口。验证 `/health`、`/api/portfolio`、`/api/assistant/status` 和新写入路径。启用 HTTPS 会话时设置 `AI_SESSION_SECURE=true`，账本访问令牌放服务器环境文件。
4. 保存 Caddy 当前配置。在停止旧 API 后，把认证后的 `/api/*` 请求转发到新后端。保持网站现有客户端身份认证。校验并重载 Caddy 后，验证活动路由和公开认证门禁。
5. 回滚时先停止新交易写入、核对新版幂等请求和旧客户端重试窗口，再启动旧后端并恢复 Caddy 配置。原持仓与交易表为同一份。保留兼容视图、约束和幂等记录，不回灌备份或删除新交易。旧版无法识别新版幂等请求。

日志查看命令为 `docker logs --tail 100 tzagent-current-backend` 和 `docker logs --tail 100 tz_agent-gateway-1`。隔离恢复命令示例见 [备份与恢复](observability-deployment.md#备份与隔离恢复)。

## 验收与限制

生产快照恢复后验证了账本映射、估值、超卖拒绝、交易同步及幂等重试。生产环境验证了健康检查、持仓只读查询、所有者会话以及 Caddy 的公开认证门禁。切换未在真实账本中录入测试交易。

星驰的 Codex 客户端调用通过，应用后端直连和普通网关请求被供应商拒绝。本次域名上线的模型配置仍为空。启用助手需要允许服务端调用的模型配置。

## 公开页面与私有 API

域名网关使用 `deploy/Caddyfile`。首页及前端路由匿名可读，访客可看到完整导航。点击「登录工作台」时，`/login` 使用已有的 HTTP Basic 凭据，成功后服务端签发有效期为 8 小时的 HTTPS 会话，随后进入持仓页。浏览器凭会话访问业务 API。

`/api/access` 仅用于驱动界面。Caddy 对所有业务 API 执行认证，匿名 API 请求返回 403 且不触发浏览器登录弹窗。发布器在服务器私有目录和 Caddy 数据卷中保存网关签名密钥。配置 `TZAGENT_API_UPSTREAM` 和 `TZAGENT_WEB_UPSTREAM` 指向实际的私网容器。公网前端容器挂载 `deploy/frontend-static.conf`，仅提供静态页面，所有后端请求由网关处理。

## 从同一提交发布前端与 API

在此仓库提交并验证变更后，在域名服务器运行 `bash deploy/release.sh /private/path/backend.env`。环境文件应来自当前部署，由管理员维护。发布器从同一 Git 提交构建两个镜像，检查候选服务和资产完整性，再通过一次 Caddy 重载同时切换前端与 API。账本继续使用原数据库。

HTML 每次重新获取。带内容哈希的 JS 和 CSS 由网关统一提供，发布前先保留上一版本 HTML 引用的文件，让已经打开的页面在切换时仍能加载原资源。共享目录不会随容器重建而消失。清理该目录时须保留仍在运行或可回滚版本引用的资产。

发布后检查首页、AI小助手入口、本次和前次的静态资源、匿名 API 拒绝及登录挑战。页面和 API 响应可通过 `X-Tzagent-Release` 核对发布标识。如果切换后检查失败，脚本自动恢复原网关配置。上一套容器继续运行，可在核对幂等记录和账本兼容性后恢复对应发布目录中的 `Caddyfile.before` 并重载 Caddy。发布记录及构建日志保存在 `/etc/tzagent/releases/`。
