FROM python:3.11-slim

WORKDIR /app

RUN apt-get update && apt-get install -y curl && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    numpy==2.2.6 onnxruntime==1.23.2 tokenizers==0.22.1

ENV RAG_EMBEDDING_DIR=/opt/tz-rag-model
RUN set -eu; mkdir -p "$RAG_EMBEDDING_DIR"; cd "$RAG_EMBEDDING_DIR"; \
    base=https://huggingface.co/Xenova/bge-small-zh-v1.5/resolve/75c43b069aac4d136ba6bc1122f995fedcfd2781; \
    curl -fsSL --retry 2 --max-time 120 "$base/tokenizer.json" -o tokenizer.json; \
    curl -fsSL --retry 2 --max-time 120 "$base/onnx/model_quantized.onnx" -o model.onnx; \
    echo '48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26  tokenizer.json' | sha256sum -c -; \
    echo '15b717c382bcb518ba457b93ea6850ede7f4f1cd8937454aa06972366cd19bcc  model.onnx' | sha256sum -c -

COPY . .

RUN mkdir -p /app/data

EXPOSE 8000

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
