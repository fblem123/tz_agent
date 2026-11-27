"""Run opt-in checks using the configured model and an isolated fixture database."""
import asyncio
import json
import os
import resource
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from aiohttp import ClientSession

CASES = [
    ("算配置比例时，报价断档的资产会计入分母吗？", "不计入分母", ("不计入", "不纳入", "排除", "不会")),
    ("下单网络断了，重试要用原编号还是换一个 Idempotency-Key？", "使用原来的", ("原来", "原有", "原先", "相同", "原 Idempotency-Key", "原Idempotency-Key")),
    ("答案的出处怎么定位到原稿？", "行号范围", ("行号",)),
    ("数据库断开时 /ready 什么状态码？", "返回 503", ("503",)),
    ("资料库支持哪些文件格式？默认保留几天？", "Markdown", ("没有", "未", "无法", "不足")),
    ("资料库支持的 Markdown 文件默认保留多少天？", None, ()),
    ("今天黄金现价是多少？", None, ()),
]


async def evaluate():
    from database import init_db
    from features.assistant.knowledge import NO_EVIDENCE, answer_question, retrieve, save_document
    from integrations.model.providers import configured_generator

    init_db()
    for path in sorted(Path(__file__).with_name("rag").joinpath("资料").glob("*.md")):
        save_document(path.stem, path.name, path.read_text(encoding="utf-8"))
    async with ClientSession() as client:
        model, error = configured_generator(client)
        assert model is not None, error
        concurrency = asyncio.Semaphore(1)

        async def check(question, expected, hints):
            async with concurrency:
                started = monotonic()
                sources = retrieve(question)
                result = await answer_question(model, question, sources)
                citations = result["citations"]
                if expected:
                    passed = any(expected in source["quote"] for source in citations) and any(
                        hint in result["message"] for hint in hints
                    )
                    if expected == "不计入分母":
                        passed = passed and not result["message"].lstrip().startswith(("会。", "会，", "是的", "计入。"))
                else:
                    passed = not citations and result["message"].startswith(NO_EVIDENCE)
                print(json.dumps({
                    "question": question, "passed": passed, "sources": len(sources),
                    "ms": round((monotonic() - started) * 1000), "answer": result["message"],
                }, ensure_ascii=False), flush=True)
                return passed

        outcomes = await asyncio.gather(*(check(*case) for case in CASES), return_exceptions=True)
        for (question, _, _), outcome in zip(CASES, outcomes):
            if isinstance(outcome, BaseException):
                print(json.dumps({"question": question, "error": type(outcome).__name__}, ensure_ascii=False))
        passed = sum(outcome is True for outcome in outcomes)
        print(json.dumps({"passed": passed, "cases": len(CASES), "max_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}))
        assert passed == len(CASES)


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        os.environ.update(DATABASE_URL=f"sqlite:///{directory}/rag.db", WORKSPACE_ISOLATION="false")
        asyncio.run(evaluate())
