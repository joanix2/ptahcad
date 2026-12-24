# syntax=docker/dockerfile:1.7
# PtahCAD Studio: one image with the FastAPI API and the built Dioxus front end.
#   docker build -t ptahcad-studio .
#   docker run -p 8000:8000 ptahcad-studio      -> http://127.0.0.1:8000

ARG DIOXUS_CLI_VERSION=0.7.10

# ---- Front end (Rust -> wasm) ----------------------------------------------
FROM rust:1-bookworm AS front
ARG DIOXUS_CLI_VERSION
RUN rustup target add wasm32-unknown-unknown \
 && curl -L --proto '=https' --tlsv1.2 -sSf \
      https://raw.githubusercontent.com/cargo-bins/cargo-binstall/main/install-from-binstall-release.sh | bash \
 && cargo binstall -y --force "dioxus-cli@${DIOXUS_CLI_VERSION}"
WORKDIR /src/frontend
COPY frontend/ ./
RUN --mount=type=cache,target=/usr/local/cargo/registry \
    --mount=type=cache,target=/src/frontend/target,id=ptahcad-front-target \
    dx build --platform web --release \
 && cp -r target/dx/ptahcad-studio/release/web/public /web

# ---- API (Python) -----------------------------------------------------------
FROM python:3.13-slim-bookworm AS api
RUN pip install --no-cache-dir "uv>=0.9,<0.10"
# OpenCascade (build123d) and MuJoCo load these shared libraries even without a display.
RUN apt-get update \
 && apt-get install -y --no-install-recommends libgl1 libglu1-mesa libglib2.0-0 libxrender1 libxext6 libsm6 libgomp1 \
 && rm -rf /var/lib/apt/lists/*
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/opt/venv UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY compiler/ compiler/
COPY backend/ backend/
RUN rm -rf compiler/tests backend/tests
RUN --mount=type=cache,target=/root/.cache/uv \
    cd backend && uv sync --frozen --no-dev

FROM python:3.13-slim-bookworm
RUN apt-get update \
 && apt-get install -y --no-install-recommends libgl1 libglu1-mesa libglib2.0-0 libxrender1 libxext6 libsm6 libgomp1 \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --create-home --home-dir /data --uid 10001 ptahcad
COPY --from=api /opt/venv /opt/venv
# Editable installs: the API finds examples/, library/ and docs/ next to compiler/src.
COPY --from=api /app /app
COPY --from=front /web /app/web
ARG GIT_SHA=dev
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    HOME=/data \
    PTAHCAD_HOST=0.0.0.0 \
    PTAHCAD_PORT=8000 \
    PTAHCAD_STATIC_DIR=/app/web \
    PTAHCAD_SCAN_INBOX=/data/scans \
    PTAHCAD_AUTH=on \
    PTAHCAD_AUTH_DIR=/data/auth \
    PTAHCAD_VERSION=${GIT_SHA}
USER ptahcad
WORKDIR /data
VOLUME /data
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4).status == 200 else 1)"
CMD ["ptahcad-studio-api"]
