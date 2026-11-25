# 智仓 Pro · 专业投研与资产工作台

前后端分离的个人股票与公募基金投研管理平台，支持实时行情估值、组合结构归因、前复权蜡烛 K 线与量价诊断、多因子选股与交易台账联动。

## 核心特性

- **持仓总览**：实时计算组合净资产、当日盈亏与累计收益率，内置重仓结构环形图与个股/基金盈亏贡献分布图，支持 UTF-8 / GBK CSV 导入导出。
- **自选观察与深度诊断**：支持纯 6 位代码或拼音简称检索添加沪深北股票、ETF 与场外基金；内置**前复权蜡烛日 K 线 + MA5/10/20 + 成交量联动副图**及多维量化评分诊断抽屉。
- **量化选股**：集成东方财富实时全维因子（PE / PB / ROE / 量比 / 主力净流入）与腾讯核心股票池高可用自动降级，支持大师预设与自定义策略持久化。
- **交易流水**：记录买入、卖出、现金分红台账，支持一键将佣金税费与分红摊薄同步至持仓成本。
- **金融级交互体验**：支持浅色投研工作台与暗黑终端双主题一键切换、等宽金融数字对齐（`tabular-nums`）及 15 秒无闪烁静默行情轮询。

## 本地开发运行

### 1. 启动后端（FastAPI · 端口 8000）

```powershell
python -m venv backend/.venv
backend\.venv\Scripts\pip install -r backend/requirements.txt
backend\.venv\Scripts\uvicorn main:app --app-dir backend --reload --reload-dir backend --host 127.0.0.1 --port 8000 --no-access-log
```

### 2. 启动前端（React + Vite · 端口 5173）

```powershell
npm --prefix frontend install
npm --prefix frontend run dev -- --host 127.0.0.1 --port 5173
```

启动后访问：`http://127.0.0.1:5173/`（API 文档位于 `http://127.0.0.1:8000/docs`）。

## 资产类型与估值

持仓、自选和交易账本使用 `stock`（股票、场内 ETF）或 `fund`（场外基金）。持仓 CSV 中的 `type` 列使用这两个固定值。非法类型会拒绝写入。

持仓页保留暂缺估值的行。只在有有效行情时计算股票市值，基金沿用账本登记金额并要求有效净值。估值不全时，组合显示已估值小计和缺失数量。仓位以可估值金额为分母。升级前的只读审计、迁移与回滚见 [回归与部署说明](tests/regression/README.md#资产类型与缺失估值)。

## Docker 一键部署

```bash
docker compose up -d --build
```

部署后访问 `http://localhost:3000`。

## 日志、预算及备份

API 返回可关联的 `X-Request-ID`，内部指标使用独立 Bearer 令牌。模型用量保存到 PostgreSQL，费用以供应商实际返回字段为准；未确认费用继续占用其预留额度。Langfuse 可选，只接收元数据。配置见 [.env.observability.example](.env.observability.example)。部署、预算、备份恢复和回滚步骤见 [部署说明](docs/observability-deployment.md)。
