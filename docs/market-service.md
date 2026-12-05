# 独立行情服务

行情服务复用现有腾讯、东方财富适配器，负责采集、字段校验、代码标准化、快照保存和查询。交易 API 统一通过行情客户端查询。React 保持调用原 API；持仓、成本和收益仍由交易后端计算。

行情镜像只包含行情供应商、独立 API、存储和定时任务所需代码。行情 PostgreSQL 和 Redis 只加入行情数据网络；交易后端仅加入行情查询网络，不需要直连行情数据库。行情服务不获取交易数据库连接、账户身份或用户交易明细。配置行情地址后，交易后端的行情请求走独立服务；未配置时支持原有内置适配器，便于按环境切换。

## 查询契约

内部 `POST /v1/query` 接收 `operation`、可选 `keys`、`limit` 和 `page`。股票与基金报价按标准代码返回，批量上限为 200；指数、搜索、K 线、基金净值历史、资金流向和筛选数据使用 `result` 键。日期和价格校验失败的记录会丢弃。搜索词不写入快照。

```json
{"operation":"stocks","keys":["600036.SH","600000"]}
```

结果包含 `records`、`stale`、`missing`。每条记录提供 `source`、UTC `fetched_at` 和 `value`。股票 `quote_time` 与基金 `nav_date` 仍表示供应商行情时点，不能用采集时间代替。报价保留人民币股价、每份基金净值和涨跌百分比等原后端字段。服务内合并刷新，先提交 PostgreSQL 快照，再写入短 TTL 的 Redis 缓存；Redis 故障时从 PostgreSQL 读取。供应商断流不覆盖可用快照，超出各类最大回退时间后返回缺失。快照最多保留七天。前端沿用原公开响应，收益依据仍按供应商日期校验。

## 启动和接入

在部署主机生成受限的配置。密码使用十六进制，避免连接 URL 的保留字符。

```bash
umask 077
printf 'MARKET_DB_PASSWORD=%s\n' "$(openssl rand -hex 24)" > /受限目录/market.env
docker compose --env-file /受限目录/market.env -f compose.market.yml up -d --build --wait
```

可以在同一环境文件中配置 `MARKET_STOCK_CODES`、`MARKET_FUND_CODES` 和 `MARKET_POLL_SECONDS`，用逗号列出定时采集标的。默认定时采集主要指数；其他查询可按需回源。行情服务默认无主机端口。

本地让原交易后端加入行情查询网络并配置内部地址：

```bash
docker compose -f docker-compose.yml -f compose.market-client.yml up -d --build
```

正式发布时，在现有交易后端私有环境文件加入 `MARKET_SERVICE_URL=http://market:8100`，并在调用现有发布脚本时设置 `TZAGENT_MARKET_NETWORK=tzagent-market-api`。先验证行情就绪以及实际数据，再发布使用该客户端的后端。若需退回内置行情，重新发布时移除 `MARKET_SERVICE_URL` 即可。停止独立行情栈用 `docker compose --env-file /受限目录/market.env -f compose.market.yml stop`，保留行情卷。

## 验证

`PYTHON_BIN=/安装了回归依赖的环境/bin/python bash tests/regression/run_market.sh` 使用独立 PostgreSQL、Redis 和可控供应商，通过真实 HTTP 验证原 API、持仓收益、无效行情、缓存以及重启后降级读取。引用的 Python 环境需安装后端依赖与 `httpx==0.27.2`。
