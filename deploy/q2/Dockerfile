# Build from the repo root: docker build -f deploy/q2/Dockerfile -t meeting-agent:0.1.0 .
# Secrets (JWT_SECRET, GATEWAY_API_KEY) are injected at run time from the K8s Secret, never baked in.
# The login hashes src/q2/seed/passwords.json are copied with src/q2 and must exist before building: generate them
# once with scripts/q2_seed_passwords.py, which prints each plaintext password to the operator only.

FROM python:3.11-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.10.12 /uv /usr/local/bin/uv
ENV UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1
WORKDIR /app
COPY pyproject.toml uv.lock .python-version ./
# The project is packaged as q1, so it is not installed; q2 runs from /app/src via PYTHONPATH.
RUN uv sync --frozen --no-dev --no-install-project

FROM python:3.11-slim
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin app
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
COPY src/q2 /app/src/q2
ENV PATH=/app/.venv/bin:$PATH PYTHONPATH=/app/src PYTHONUNBUFFERED=1
USER 10001
EXPOSE 8000
CMD ["uvicorn", "--factory", "q2.api:app_from_env", "--host", "0.0.0.0", "--port", "8000"]
