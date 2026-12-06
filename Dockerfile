# The API and UI on CPU, for Cloud Run (or any container host). See deploy/README.md.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    FASTEMBED_CACHE_PATH=/app/models REGINTEL_DEVICE=cpu HOST=0.0.0.0 PORT=8080
WORKDIR /app

COPY deploy/requirements.txt deploy/requirements.txt
RUN pip install -r deploy/requirements.txt

# Code, config, synthetic internal documents and the processed corpus (chunks + embedding cache; not in git).
COPY answer answer
COPY api api
COPY config config
COPY evals evals
COPY ingest ingest
COPY internal_docs internal_docs
COPY retrieval retrieval
COPY data/processed/chunks.jsonl data/processed/chunks.jsonl
# What the corpus holds (per-unit version dates) and how current it was at deploy (ingest/freshness.py).
COPY data/processed/manifest.json data/processed/freshness.json data/processed/
COPY data/processed/embeddings/emb_BAAI_bge-small-en-v1.5.npz data/processed/embeddings/

# Download both models and embed anything not yet cached now, so a new instance starts without network calls.
RUN REGINTEL_ANSWERER=extractive REGINTEL_FRESHNESS=0 python -c "from api.app import default_service, warm; warm(default_service())" \
    && useradd --create-home app && chown -R app /app
USER app

# REGINTEL_WARMUP builds every role's index before the first request (Cloud Run waits for the port to open).
ENV REGINTEL_WARMUP=1
EXPOSE 8080
CMD ["python", "-m", "api"]
