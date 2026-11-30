# syntax=docker/dockerfile:1
# Imagem fixada por digest para build reproduzível.
FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/srv/vetorml/app

RUN groupadd --system --gid 10001 vetorml \
    && useradd --system --uid 10001 --gid vetorml --home-dir /srv/vetorml --shell /usr/sbin/nologin vetorml

WORKDIR /srv/vetorml
COPY requirements.txt .
RUN pip install --require-hashes -r requirements.txt

# Modelo de embeddings (VETORML-02): intfloat/multilingual-e5-small, licença MIT, fixado por commit e SHA-256.
# ONNX quantizado int8; sem PyTorch. O processo confere o SHA-256 de novo ao carregar.
ARG E5_REV=614241f622f53c4eeff9890bdc4f31cfecc418b3
ADD --chmod=444 --checksum=sha256:dd476dd0c2514e9b9be83aeb3853fac0763e0bdf4a71645407587d77c48a2d88 \
    https://huggingface.co/intfloat/multilingual-e5-small/resolve/${E5_REV}/onnx/model_qint8_avx512_vnni.onnx \
    /srv/vetorml/models/multilingual-e5-small/onnx/model_qint8_avx512_vnni.onnx
ADD --chmod=444 --checksum=sha256:0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39 \
    https://huggingface.co/intfloat/multilingual-e5-small/resolve/${E5_REV}/onnx/tokenizer.json \
    /srv/vetorml/models/multilingual-e5-small/onnx/tokenizer.json
RUN chmod -R a+rX /srv/vetorml/models

COPY alembic.ini ./
COPY migrations ./migrations
COPY app ./app

FROM base AS test
COPY requirements-dev.txt .
RUN pip install --require-hashes -r requirements-dev.txt
COPY tests ./tests
COPY eval ./eval
USER vetorml
CMD ["python", "-m", "pytest", "-q", "tests"]

FROM base AS runtime
USER vetorml
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=3s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2).status == 200 else 1)"]
# limit-concurrency: acima do limite o uvicorn responde 503 em vez de enfileirar sem fim.
CMD ["sh", "-c", "exec uvicorn vetorml.main:app --host 0.0.0.0 --port 8000 --workers ${VETORML_API_WORKERS:-1} --limit-concurrency ${VETORML_API_MAX_CONCURRENCY:-32} --timeout-keep-alive 5 --no-access-log --no-server-header"]
