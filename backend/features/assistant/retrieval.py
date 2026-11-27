"""Hybrid lexical and domain-concept retrieval with an evidence reranker."""
import re
import unicodedata
from collections import Counter
from heapq import nlargest

from features.assistant import knowledge_repository as repository

WORDS = re.compile(r"[a-z0-9]+|[\u3400-\u9fff]+")
STOP = {
    "the", "and", "is", "of", "to", "in", "a", "an", "请问", "什么", "如何", "怎么", "是否", "一下",
    "哪些", "多少", "告诉", "我想", "能不", "不能", "会不", "不会", "处理", "时候", "这个",
}
# Small, auditable vocabulary for the current workspace domain. Matching an alias
# recalls its concept but does not rewrite the question or alter source text.
CONCEPTS = (
    ("仓位占比", "配置比例", "资产占比", "组合权重", "仓位权重", "分母"),
    ("行情缺失", "缺失行情", "没有行情", "报价断档", "没有报价", "缺少报价", "无法估值", "估值缺口"),
    ("重试", "响应丢失", "网络断了", "网络中断", "重复提交", "请求超时"),
    ("幂等键", "防重号", "idempotency-key", "去重键", "重复请求编号"),
    ("引用", "出处", "原稿", "来源", "行号", "证据"),
    ("历史会话", "以前的聊天", "历史聊天", "引用快照", "对话记录"),
    ("更新资料", "删除资料", "删除笔记", "撤下笔记", "资料更新"),
    ("进程存活", "进程能否响应", "还活着", "存活探针", "存活", "/health"),
    ("就绪", "可接收请求", "数据库断开", "数据库不可用", "/ready"),
    ("回滚", "退回前一版", "恢复上一版", "上一版容器", "旧版本"),
)
GENERIC = {"资产", "持仓", "文件", "资料", "内容", "交易", "用户", "数据", "问题", "今天", "以后"}


def normalize(value):
    return unicodedata.normalize("NFKC", value).casefold()


def tokens(value):
    for match in WORDS.finditer(normalize(value)):
        word = match.group()
        parts = [word] if word.isascii() or len(word) == 1 else (
            word[i:i + 2] for i in range(len(word) - 1)
        )
        yield from (part for part in parts if part not in STOP)


def active_concepts(value):
    text = normalize(value)
    return {index for index, aliases in enumerate(CONCEPTS) if any(alias in text for alias in aliases)}


def _expanded(concepts):
    return {token for index in concepts for alias in CONCEPTS[index] for token in tokens(alias)} - GENERIC


def retrieve(question, limit):
    query = set(list(dict.fromkeys(tokens(question)))[:32]) - GENERIC
    concepts = active_concepts(question)
    search_terms = query | _expanded(concepts)
    if not search_terms:
        return []
    # Each recall channel retains a small shortlist. Only those candidates are reranked.
    lexical = []
    conceptual = []
    for chunk, title, filename in repository.matching_chunks(search_terms):
        body = Counter(tokens(chunk.content))
        heading = set(tokens(chunk.heading))
        source_concepts = active_concepts(f"{chunk.heading} {chunk.content}")
        exact_body = query & body.keys()
        exact_heading = query & heading
        concepts_in_source = concepts & source_concepts
        lexical_score = sum(2 + min(2, body[term]) for term in exact_body) + len(exact_heading)
        concept_score = len(concepts_in_source)
        if not concept_score and len(exact_body | exact_heading) < 2 and not any(
            term.isascii() and len(term) >= 3 for term in exact_body
        ):
            continue
        source = {"document_id": chunk.document_id, "title": title, "filename": filename,
                  "heading": chunk.heading, "start_line": chunk.start_line,
                  "end_line": chunk.end_line, "excerpt": chunk.content}
        candidate = (chunk.id, lexical_score, concept_score, len(exact_body), source)
        if lexical_score:
            lexical.append(candidate)
        if concept_score:
            conceptual.append(candidate)
    lexical = nlargest(24, lexical, key=lambda row: (row[1], -row[0]))
    conceptual = nlargest(24, conceptual, key=lambda row: (row[2], row[1], -row[0]))
    merged = {row[0]: row for row in lexical + conceptual}
    lexical_ranks = {row[0]: index for index, row in enumerate(lexical, 1)}
    concept_ranks = {row[0]: index for index, row in enumerate(conceptual, 1)}

    def evidence_rank(row):
        key, _, concept_score, body_hits, _ = row
        fusion = (1 / (12 + lexical_ranks[key]) if key in lexical_ranks else 0)
        fusion += (1 / (12 + concept_ranks[key]) if key in concept_ranks else 0)
        return fusion + 0.13 * concept_score + 0.03 * body_hits, -key

    return [{"id": rank, **row[4]} for rank, row in
            enumerate(nlargest(limit, merged.values(), key=evidence_rank), 1)]
