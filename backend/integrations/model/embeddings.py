"""Optional local CPU embeddings. No document text leaves the process."""
import hashlib
import os
from collections import OrderedDict
from functools import lru_cache
from pathlib import Path
from threading import Lock

QUERY_PREFIX = "为这个句子生成表示以用于检索相关文章："
_lock = Lock()
_passages = OrderedDict()
CACHE_SIZE = 4096


@lru_cache(maxsize=1)
def _load(path):
    import numpy as np
    import onnxruntime as ort
    from tokenizers import Tokenizer

    tokenizer = Tokenizer.from_file(str(path / "tokenizer.json"))
    tokenizer.enable_truncation(max_length=256)
    tokenizer.enable_padding()
    options = ort.SessionOptions()
    options.intra_op_num_threads = 1
    options.inter_op_num_threads = 1
    options.enable_cpu_mem_arena = False
    session = ort.InferenceSession(str(path / "model.onnx"), options, providers=["CPUExecutionProvider"])
    return tokenizer, session, np


def validate_configuration():
    path = os.getenv("RAG_EMBEDDING_DIR")
    if path and any(not (Path(path) / file).is_file() for file in ("model.onnx", "tokenizer.json")):
        raise RuntimeError("RAG_EMBEDDING_DIR must contain model.onnx and tokenizer.json")


def enabled():
    return bool(os.getenv("RAG_EMBEDDING_DIR"))


def _encode(texts, model):
    tokenizer, session, np = model
    encoded = tokenizer.encode_batch(texts)
    inputs = {
        "input_ids": np.asarray([item.ids for item in encoded], dtype=np.int64),
        "attention_mask": np.asarray([item.attention_mask for item in encoded], dtype=np.int64),
        "token_type_ids": np.asarray([item.type_ids for item in encoded], dtype=np.int64),
    }
    vectors = session.run(["last_hidden_state"], inputs)[0][:, 0, :]
    return vectors / np.maximum(np.linalg.norm(vectors, axis=1, keepdims=True), 1e-12)


def query_vector(question):
    with _lock:
        return _encode([QUERY_PREFIX + question], _load(Path(os.environ["RAG_EMBEDDING_DIR"])))[0]


def passage_scores(vector, passages):
    path = Path(os.environ["RAG_EMBEDDING_DIR"])
    # Serializes local inference and cache misses across concurrent requests.
    with _lock:
        keys = [(path, hashlib.sha256(text.encode("utf-8")).digest()) for text in passages]
        missing = {key: text for key, text in zip(keys, passages) if key not in _passages}
        if missing:
            for key, vector_row in zip(missing, _encode(list(missing.values()), _load(path))):
                _passages[key] = vector_row.copy()
        scores = []
        for key in keys:
            scores.append(float(vector @ _passages[key]))
            _passages.move_to_end(key)
        while len(_passages) > CACHE_SIZE:
            _passages.popitem(last=False)
        return scores
