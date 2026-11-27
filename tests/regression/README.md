# 项目回归

[v28 性能与资源报告](performance-report-v28.md)记录隔离环境的固定频率压测、容器资源以及单独的外部接口采样。

[v28 上线验收报告](acceptance-report-v28.md)包含业务门槛、缺陷及桌面和手机端到端复跑命令。

用例明细见 [cases.csv](cases.csv)。历史全项目回归见 [report.txt](report.txt)，本轮资产类型、估值及交易复测见 [asset-valuation-report.txt](asset-valuation-report.txt)。

## 后端与恢复

```bash
python3 -m venv .venv
.venv/bin/pip install -r backend/requirements.txt httpx==0.27.2
PYTHON_BIN=.venv/bin/python TEST_LOG_DIR=/tmp/tz-regression bash tests/regression/run.sh
```

套件使用临时 SQLite、仅绑定回环的 PostgreSQL，以及临时 HTTP 模型和 Langfuse 模拟端点。测试数据为合成夹具；脚本在运行前清除继承的部署配置。结束会停止临时数据库容器。预期失败用例表示已复现但尚未修复的产品缺陷；运行器退出成功时仍需阅读报告。修复后移除相应用例的预期失败标记。

## 模型切换与运维回归

后端全集包含 `model_providers.py`、助手、RAG、会话隔离、日志脱敏及数据库就绪检查。单独运行适配器切换测试：

```bash
PYTHONPATH=backend .venv/bin/python tests/regression/model_providers.py
```

测试启动隔离的 HTTP 桩，按配置切换兼容 Chat Completions 和原生 Ollama，检查结构化输出、限流重试、超时、鉴权失败、脱敏字段及 DeepSeek 的自动选择。DeepSeek JSON 模式由助手用例另行覆盖。部署环境切换供应商后，还需用已授权的测试账号执行一次真实只读查询并核对日志中的 `provider`。

## 资料问答评测

```bash
PYTHONPATH=backend .venv/bin/python tests/regression/rag_eval.py
```

评测通过鉴权接口导入四份项目资料，涵盖持仓估值、交易幂等、资料引用和服务探测。题库含真实业务口径衍生的问法、同义改写和应拒答的问题。每道可答题标注原文文件与证据片段，一次评测输出首条命中、前五条命中和无关题拒答率。标准回归覆盖 18 题，并要求至少 80% 首条命中、全部可答题在前五条找到证据、全部无关题不返回资料。新增资料或修订领域词表时，应同时补充独立改写、近域缺证和跨文档问题，避免只用词表中已有的表达评估。评测数据库会随运行销毁。首次对比使用同一组 12 道可答题，首条证据命中从 8 道增至 12 道，前五条从 9 道增至 12 道。加入 4 道独立改写题后，16 道可答题均首条命中，2 道无关题均无召回。

Docker API 镜像固定并校验本地 BGE 小模型权重，默认启用向量检索。直接用 Python 运行时，`RAG_EMBEDDING_DIR` 默认留空，只启用关键词通道。设置它时目录必须包含与镜像一致的 `model.onnx` 和 `tokenizer.json`，并安装 Dockerfile 中固定版本的 ONNX Runtime、NumPy 和 Tokenizers。使用 `rag_eval.py --require-vectors` 强制验证向量通道，另测一条关键词漏召回的同义问法。输出包含 Recall@5、MRR、冷启动和热检索耗时。

向量在容器内计算，使用有上限的进程缓存。现存资料按需编码，无数据库迁移或回填。小资料库使用逐块余弦匹配，材料增多时可观察首次编码和热路径延迟。`tz_rag_retrieval_seconds` 记录检索策略与耗时，`tz_rag_answers_total` 记录回答、缺证和错误。模型日志通过请求标识关联用量及供应商费用，供应商未返回实际费用时记录 Token 和未确认费用。

`rag_live.py` 可在与部署相同的后端环境中复测已配置模型。用部署环境现有的安全方式加载模型设置后，从项目根目录运行：

```bash
PYTHONPATH=backend python tests/regression/rag_live.py
```

脚本自行创建临时数据库，只向模型发送夹具问题及其证据。它包含真实调用和供应商用量，适合切换供应商或发布提示词前手动运行。检查项包括同义问法、局部可答、召回近域资料但无答案，以及完全无匹配。服务端校验每条结论引用的证据行，拒绝引用中没有的阿拉伯数字。评测用期望证据和关键答案检查模型对原文的解释。

## Chromium 与生产前端包

```bash
bash tests/regression/run_browser.sh
docker compose config --quiet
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

## A-02 基金净值日收益

普通基金持仓金额是登记快照，可由手工录入、CSV 或交易同步产生。它不自带可核实的净值日或金额时点，仍用于登记资产和累计收益的原有口径。日收益有独立依据。旧记录无需回填，缺依据时日收益为 `null`，界面显示「暂缺」。

持仓行的「收益依据」可录入当前和前一净值日之间的平台确认记录。接口为 `PUT /api/portfolio/{id}/fund-period`，提交 `nav_date`、`previous_nav_date`、`confirmed: true` 和以下一种口径：

| basis | 必填 | 计算 |
| --- | --- | --- |
| `opening_amount` | 已确认无资金变动及对应期初金额 | 期初金额 ×（期末单位净值 ÷ 期初单位净值 − 1） |
| `closing_amount` | 已确认无资金变动及对应期末金额 | 期末金额 − 期末金额 × 期初单位净值 ÷ 期末单位净值 |
| `shares` | 期初、期末确认份额，逐笔已生效申赎 | 期末份额 × 期末净值 − 期初份额 × 期初净值 − 申购净额 − 申购费用 + 赎回毛额 − 赎回费用 |

申赎明细包含类型、生效日期、确认份额、金额和费用。同日记录按提交顺序复算，期末份额必须与复算相同，期间份额不可为负。已知本地申赎的方向和笔数需被确认记录覆盖。日收益依据由用户按外部对账单确认，平台不直接同步券商确认记录。分红、拆分等其他资金或份额事件暂不支持，未取得足够确认记录时留空。过期净值、净值日期不匹配或净值被更正都会使对应收益显示暂缺。

每个工作台新增 `fund_periods`，保存持仓 ID、两端净值与日期及确认记录。首次启动按相同方式增量创建，回滚不删表。摘要 `today_profit` 仅为股票日盈亏，基金提供 `fund_daily_by_date`，每组有金额、缺失基金数和不完整标识。其他净值日和无日期基金计入该日的缺失数。

复验用例见 `test_fund_period_*`，覆盖上涨、下跌、零涨幅、不同净值日、申购、赎回和费用、缺净值、过期净值，以及上游更正净值后撤回已计算收益。

## A-01 已同步流水保护

`PUT /api/transactions/{id}` 和 `DELETE /api/transactions/{id}` 遇到已同步流水时返回 HTTP 409，响应包含 `code: "SYNCED_TRANSACTION_IMMUTABLE"` 和可直接展示的 `detail`。未同步流水仍可编辑和删除。

批量接口 `POST /api/transactions/bulk-delete` 接收 `{"ids":[1,2]}`，每批 1–100 个正整数，重复 ID 只处理一次。先锁定并检查全部记录，再删除。任意记录已同步返回 409，任意记录在当前工作台不存在返回 404，整批数据保留。成功返回 `{"deleted":2}`。逐条删除、批量删除及同步使用相同的行锁和事务策略，SQLite 先取得写锁，PostgreSQL 批量按 ID 升序锁定。

禁止直接删除与完整撤销分别验收。前者由 SQLite / PostgreSQL 核心测试及桌面 / 手机端到端流程复验，两笔已同步买入在拒绝删除、刷新和重新登录后仍有两条流水和 200 股。完整撤销待实现，需要保留原记录、原因和状态，按交易时间顺序重放并校验历史余额与收益，并在同一事务更新相关数据。

## 交易方向与字段校验

创建、编辑和批量导入共用交易模型。方向只能为 `buy`（买入）、`sell`（卖出）、`dividend`（现金分红）。股票买卖需要正股数和正单价，股数最多四位小数。基金账本按金额维护，基金买卖需要正金额、最多两位小数，提供的份额或净值也必须为正。费用不得为负。现金分红须有正分红金额，费用不得超过分红金额，不要求股数和单价。

`PUT /api/transactions/{id}` 用同一交易模型完整替换未同步流水，传入 `sync_portfolio: true` 可在同一事务更新持仓；已同步流水返回 409。`POST /api/transactions/import` 接收 JSON `{"transactions":[...]}`，每批 1–100 笔，默认仅记流水，整批校验及提交。两者都需要 `Idempotency-Key`。批量请求按输入顺序执行。

新表带方向 CHECK。旧 SQLite 表启动时增量安装写入触发器，旧 PostgreSQL 表增量增加 CHECK NOT VALID，旧记录仍可查阅并通过编辑未同步流水纠正。部署前可用 `SELECT id, action FROM transactions WHERE action NOT IN ('buy','sell','dividend');` 盘点旧记录。无需在升级时自动更改记录；回滚应用保留约束，避免非法方向重新写入。

## 资产类型与缺失估值

资产类型固定为 `stock`（股票与场内 ETF）和 `fund`（场外基金）。非法类型由 API 拒绝，持仓 CSV 有非法类型时整批回滚。新库使用 CHECK，旧 SQLite 启动时安装 INSERT / UPDATE 触发器，旧 PostgreSQL 启动时添加 CHECK NOT VALID。旧非法类型记录保留，读取时标记为未知类型。

股票市值使用股数乘以有效价格。基金账本目前以登记金额维护，有有效净值时以该金额作为估值。基金成本仍按登记金额和登记收益率推算。价格、净值或时间缺失及行情失效时，持仓保留，市值、盈亏和占比返回 `null`。行情有效期按 96 小时计算，基金从净值日结束起算。这个口径没有使用交易日历。部分缺失时金额是已知小计，仓位以可估值金额为分母，组合收益率以可比较成本为分母。全量缺失返回 `null`，空组合返回零。

升级顺序为停止账本写入、制作可验证的备份、在隔离环境恢复并审计，然后按原部署方式更新应用。启动应用会自动安装约束。生产使用前备份恢复命令见 [部署说明](../../docs/observability-deployment.md#备份与隔离恢复)。审计脚本仅输出汇总，用法如下。

```bash
.venv/bin/python scripts/audit_ledger.py --sqlite /path/to/restored/investment.db
.venv/bin/python scripts/audit_ledger.py --pg-container restored-ledger --database tzagent
```

审计按标准化代码核对已同步流水和当前数量。它假设期初数量为零，因此输出的差额和重复候选需要人工与期初快照、成交确认、补录时间及费用单据核对。同日同量交易可以是独立成交。重算前还需确认成本法及手续费、分红、拆分等公司行动规则。脚本不改动记录。应用回滚可保留已安装的写入约束，避免旧程序再次写入非法类型。若需要回到升级前的数据状态，应先核对备份截止时间和升级后新增交易，再在隔离环境恢复。
