# Dockerfile — AXIOM backend image (multi-stage, non-root). Requires auth + RS256 keys; see PRODUCTION.md.
FROM python:3.12-slim AS builder
ENV PIP_NO_CACHE_DIR=1
WORKDIR /src
RUN pip install --upgrade pip build
COPY pyproject.toml README.md LICENSE alembic.ini ./
COPY axiom ./axiom
RUN python -m build --wheel -o /wheels

FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    AXIOM_AUTH_REQUIRED=true \
    AXIOM_EBPF_ENABLED=false
COPY --from=builder /wheels /wheels
RUN pip install --upgrade pip && pip install /wheels/*.whl && rm -rf /wheels
RUN useradd --system --uid 10001 --create-home --home-dir /home/axiom axiom \
    && mkdir -p /data && chown axiom:axiom /data
USER 10001
WORKDIR /home/axiom
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4).status == 200 else 1)"]

# Binding 0.0.0.0 makes `axiom serve` refuse to start unless AXIOM_AUTH_REQUIRED=true and valid
# RS256 keys (AXIOM_JWT_PRIVATE_KEY_PATH / AXIOM_JWT_PUBLIC_KEY_PATH) are provided. It migrates first.
CMD ["axiom", "serve", "--host", "0.0.0.0"]
