"""Keyword and semantic recall, evidence reranking and local context expansion."""
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from heapq import heappush, heapreplace, nlargest
from itertools import islice

from integrations.model import embeddings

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


FOLLOW_UP = re.compile(
    r"^(?:那(?:么|如果|要是)?|再问|接着|刚才|上面|前面|同样|另外呢)|"
    r"(?:这个|这种|那个|它|上述|上一个|上一笔|前者|后者|刚才|同一个)|"
    r"^(?:如果|要是).{1,48}呢[？?]?$|^[\w/.-]{1,18}呢[？?]?$"
)
CONDITIONS = re.compile(
    r"/[a-z][a-z0-9/_-]*|\b(?:sh|sz|bj)\d{6}\b|\b\d{6}(?:\.(?:sh|sz|bj|of))?\b|"
    r"\d{4}[-年]\d{1,2}[-月]\d{1,2}日?|\d+(?:\.\d+)?%|\b(?:http\s*)?[1-5]\d{2}\b|"
    r"(?<![a-z])(?:idempotency-key|stock|fund)(?![a-z])|今天|昨日|昨天|当日|盘中|场内|场外|卖出|买入"
)
SHORTLIST = 24
VECTOR_MINIMUM = 0.44


@dataclass
class Candidate:
    key: int
    ordinal: int
    digest: str
    source: dict
    lexical: float
    concepts: int
    body_hits: int
    condition_hits: int
    semantic: float


def is_follow_up(question):
    return FOLLOW_UP.search(question.strip()) is not None and len(question) <= 160


def keywords(text):
    return set(list(dict.fromkeys(tokens(text)))[:32]) - GENERIC


def _make_candidate(row, semantic, query, inherited, concepts, conditions):
    chunk, title, filename, digest = row
    body = Counter(tokens(chunk.content))
    heading = set(tokens(chunk.heading))
    source_concepts = active_concepts(f"{chunk.heading} {chunk.content}")
    exact_body = query & body.keys()
    exact_heading = query & heading
    concepts_in_source = concepts & source_concepts
    inherited_hits = inherited & (body.keys() | heading)
    lexical = sum(2 + min(2, body[term]) for term in exact_body) + len(exact_heading)
    lexical += 2 * len(concepts_in_source) + 0.5 * len(inherited_hits)
    keyword_match = concepts_in_source or len(exact_body | exact_heading) >= 2 or any(
        term.isascii() and len(term) >= 3 for term in exact_body
    ) or len(inherited_hits) >= 3
    text_conditions = set(CONDITIONS.findall(normalize(f"{chunk.heading} {chunk.content}")))
    source = {"document_id": chunk.document_id, "title": title, "filename": filename,
              "heading": chunk.heading, "start_line": chunk.start_line,
              "end_line": chunk.end_line, "excerpt": chunk.content}
    return Candidate(chunk.id, chunk.ordinal, digest, source, lexical if keyword_match else 0,
                     len(concepts_in_source), len(exact_body), len(conditions & text_conditions), semantic)


def _keep(heap, score, candidate):
    item = (score, -candidate.key, candidate)
    if len(heap) < SHORTLIST:
        heappush(heap, item)
    elif item[:2] > heap[0][:2]:
        heapreplace(heap, item)


def retrieve(question, limit, topics=(), cancel=None):
    query = keywords(question)
    inherited = keywords(" ".join(topics)) - query
    concepts = active_concepts(question) | active_concepts(" ".join(topics))
    search_terms = query | inherited | _expanded(concepts)
    conditions = set(CONDITIONS.findall(normalize(question)))
    dense = embeddings.enabled()
    if not search_terms and not dense:
        return []
    question_text = "；".join([question, *(topic[:160] for topic in topics)])
    vector = embeddings.query_vector(question_text) if dense else None
    keyword, semantic = [], []
    rows = repository.search_chunks(None if dense else search_terms)
    try:
        while batch := list(islice(rows, 12)):
            if cancel is not None and cancel.is_set():
                return []
            scores = embeddings.passage_scores(vector, [
                f"{row[1]}\n{row[0].heading}\n{row[0].content}" for row in batch
            ]) if dense else [0.0] * len(batch)
            for row, score in zip(batch, scores):
                candidate = _make_candidate(row, score, query, inherited, concepts, conditions)
                if candidate.lexical:
                    _keep(keyword, candidate.lexical, candidate)
                if score >= VECTOR_MINIMUM:
                    _keep(semantic, score, candidate)
    finally:
        rows.close()

    keyword_ranks = {row.key: index for index, (_, _, row) in enumerate(sorted(keyword, reverse=True), 1)}
    semantic_ranks = {row.key: index for index, (_, _, row) in enumerate(sorted(semantic, reverse=True), 1)}
    merged = {row.key: row for _, _, row in keyword + semantic}

    def evidence_rank(row):
        fusion = sum(1 / (12 + ranks[row.key]) for ranks in (keyword_ranks, semantic_ranks) if row.key in ranks)
        return (fusion + 0.13 * row.concepts + 0.03 * row.body_hits + 0.09 * row.condition_hits
                + 0.26 * max(0, row.semantic - VECTOR_MINIMUM)), -row.key

    ranked = nlargest(SHORTLIST, merged.values(), key=evidence_rank)
    selected = []
    seen = set()
    for candidate in ranked:
        text = normalize(candidate.source["excerpt"]).strip()
        if text not in seen:
            selected.append(candidate)
            seen.add(text)
        if len(selected) >= limit:
            break
    seeds = selected[:2]
    neighbors = repository.neighboring_chunks([
        (row.source["document_id"], row.digest, row.source["heading"], row.ordinal) for row in seeds
    ])
    for row in sorted(neighbors, key=lambda item: (item[0].document_id, item[0].ordinal)):
        chunk = row[0]
        text = normalize(chunk.content).strip()
        if text in seen or not chunk.heading:
            continue
        candidate = _make_candidate(row, 0, query, inherited, concepts, conditions)
        sibling = next(seed for seed in seeds if seed.source["document_id"] == chunk.document_id
                       and seed.source["heading"] == chunk.heading and abs(seed.ordinal - chunk.ordinal) == 1)
        consecutive = (chunk.start_line <= sibling.source["end_line"] + 2
                       and chunk.end_line >= sibling.source["start_line"] - 2)
        if not consecutive:
            continue
        if len(selected) == limit:
            relevant = candidate.condition_hits or re.search(r"例外|前提|仅限|否则|必须", chunk.content)
            if not relevant or len(selected) <= len(seeds):
                continue
            selected[-1] = candidate
        else:
            selected.append(candidate)
        break
    return [{"id": rank, **row.source} for rank, row in enumerate(selected, 1)]
