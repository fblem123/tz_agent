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
