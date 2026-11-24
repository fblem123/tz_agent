# 项目回归

用例明细见 [cases.csv](cases.csv)，实测结论见 [report.txt](report.txt)。

## 后端、任务与恢复

```bash
python3 -m venv .venv
.venv/bin/pip install -r backend/requirements.txt httpx==0.27.2
PYTHON_BIN=.venv/bin/python TEST_LOG_DIR=/tmp/tz-regression bash tests/regression/run.sh
```

套件使用临时 SQLite、仅绑定回环的 PostgreSQL/pgvector 与 Redis，以及临时 HTTP 模型和 Langfuse 模拟端点。Celery worker 和 beat 为真实进程。测试数据为合成夹具；脚本在运行前清除继承的部署配置。结束会停止临时数据库容器。预期失败用例表示已复现但尚未修复的产品缺陷；运行器退出成功时仍需阅读报告。修复后移除相应用例的预期失败标记。

## Chromium 与生产前端包

```bash
bash tests/regression/run_browser.sh
docker compose --profile research --profile reports config --quiet
```

浏览器使用构建后的前端容器和真实 Chromium。CSV 下载走实际 Nginx 与 FastAPI。其余浏览器交互使用模拟 API，后端行为由集成套件单独校验。套件需要 Docker，并会下载测试镜像和 Playwright。

## 卖出同步回归

流水、持仓和同步标志在一个事务内提交。SQLite 在读取余额前取得写锁，PostgreSQL 按标的加事务级锁并锁定持仓行。测试覆盖当前可卖数量提示、股票和基金正数校验、超卖、资金与股数扣减、事务回滚、同标的并发卖出、同一流水重复同步和历史卖出守卫。

历史卖出可以仅记流水。由于现有账本允许直接编辑及导入持仓，没有足够的历史基线重放持仓和成本，卖出同步限北京时间当日。账本可卖数量按持有数量计算，没有单独的交割、冻结或券商可卖数量数据。

PostgreSQL 复测请向 `CORE_REGRESSION_DATABASE_URL` 提供一个全新且空的隔离数据库，然后运行 `PYTHONPATH=backend .venv/bin/python tests/regression/core.py`。测试会拒绝已有表的数据库。

## 交易请求幂等回归

创建流水 `POST /api/transactions` 和手动同步 `POST /api/transactions/{id}/sync` 均要求 `Idempotency-Key` 请求头，值为 UUID。每次独立提交生成新编号。遇到超时或响应丢失，使用相同编号及原请求内容重试。编号缺失或格式错误返回 422。同一编号同一内容返回首次提交的响应，内容或操作不同返回 409。不能从旧版直接调用这两个写入接口而省略请求头；发布需同时更新前后端和外部调用方。

当前项目由服务端把交易归属到唯一共享账本，客户端不能指定账户。应用启动时会在现有 SQLite 或 PostgreSQL 中增量创建 `transaction_requests`，复合主键为 `account_id, request_id`。旧流水无需回填。幂等响应随库备份，删除流水后也保留，以防迟到的重试重新入账。回滚应用无需删表，旧版本会失去防重复保护。

浏览器在同一打开的交易表单中保存首次已发送的内容和请求编号，手工更改表单或另开一笔交易时生成新编号。手动同步在同一页面内按流水保存编号。刷新页面不会恢复未确认的前端请求状态。外部调用方应自行持久化编号，确保跨进程重试仍能重放。

回归用例覆盖同编号并发、异内容冲突、不同编号的相同交易、账户主键隔离、持仓和流水写入后异常回滚、删流水后重放，以及浏览器收到网络错误后复用请求编号。正文见 `transaction-idempotency-report.txt`。
