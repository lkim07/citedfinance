# syntax=docker/dockerfile:1
# One image = the built frontend + the backend (Phase 11-1, decision 050)
# Secrets (.env) and data (data/) are not in the image: they come from env_file and a volume at run time

# ---------- Stage 1: build the frontend (node exists only in this stage, not in the final image) ----------
FROM node:22-bookworm-slim AS frontend
WORKDIR /frontend
# Copy the package list first: when only code changes, the npm ci layer comes from cache
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
# Empty value = requests go to the same origin (/ask). One server serves both the UI and the API
ENV VITE_API_URL=""
RUN npm run build

# ---------- Stage 2: backend ----------
FROM ghcr.io/astral-sh/uv:python3.13-bookworm-slim AS app
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    HF_HOME=/opt/hf \
    PYTHONUNBUFFERED=1 \
    UV_HTTP_TIMEOUT=300
WORKDIR /app

# Dependencies: pyproject and lock first (the slowest layer and the one that changes least)
COPY backend/pyproject.toml backend/uv.lock backend/
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --project backend --frozen --no-dev --no-install-project
ENV PATH="/app/backend/.venv/bin:$PATH"

# Bake the embedding model into the image so the container does not download it on every start
RUN python -c "from sentence_transformers import SentenceTransformer; SentenceTransformer('BAAI/bge-small-en-v1.5')"
# The model is already in the image: do not ask the HF Hub at startup (starts without network, and faster)
ENV HF_HUB_OFFLINE=1

# Things that change often go last
COPY backend/ backend/
COPY --from=frontend /frontend/dist frontend/dist
ENV FRONTEND_DIST=/app/frontend/dist

# GHCR links this image (package) to the repository, so CI's GITHUB_TOKEN can push to it (11-5b)
LABEL org.opencontainers.image.source="https://github.com/lkim07/citedfinance"

EXPOSE 8000
# Working directory is /app: the code's relative path "data/..." points at the volume (/app/data)
CMD ["uvicorn", "main:app", "--app-dir", "backend/api", "--host", "0.0.0.0", "--port", "8000"]