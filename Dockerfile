# syntax=docker/dockerfile:1

FROM python:3.12-slim AS base
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        tesseract-ocr tesseract-ocr-eng tesseract-ocr-tel \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --system --uid 10001 --home-dir /data --shell /usr/sbin/nologin app \
    && install -d -o app -g app /data /data/storage

FROM python:3.12-slim AS venv
COPY requirements.lock.txt /tmp/
RUN --mount=type=cache,target=/root/.cache/pip \
    python -m venv --without-pip /opt/venv \
    && pip --python /opt/venv/bin/python install --no-deps -r /tmp/requirements.lock.txt

FROM base AS app
COPY --from=venv /opt/venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH \
    LD_LIBRARY_PATH=/opt/venv/lib/python3.12/site-packages/nvidia/cublas/lib:/opt/venv/lib/python3.12/site-packages/nvidia/cudnn/lib \
    PYTHONPATH=/app/backend/src \
    PYTHONUNBUFFERED=1 \
    HF_HOME=/data/huggingface
# VARIANT=gpu adds the CUDA libraries that Whisper needs (3 GB). Loading them here makes a broken
# combination fail the build instead of the first conversation.
ARG VARIANT=cpu
COPY requirements.gpu.txt /tmp/
RUN if [ "$VARIANT" = gpu ]; then \
        pip --python /opt/venv/bin/python install --no-cache-dir --no-deps -r /tmp/requirements.gpu.txt \
        && python -c "import ctypes; [ctypes.CDLL(name) for name in ('libcublas.so.12', 'libcudnn.so.9')]"; \
    fi

WORKDIR /app
ENV STORAGE_DIR=/data/storage
COPY pyproject.toml ./
COPY docker/ docker/
COPY frontend/ frontend/
COPY backend/ backend/
RUN python -m compileall -q backend/src && chmod 0755 docker/entrypoint.sh

USER app
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=90s --start-interval=3s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4)"]
CMD ["/app/docker/entrypoint.sh"]
