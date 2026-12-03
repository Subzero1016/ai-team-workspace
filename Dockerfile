FROM python:3.12-slim
WORKDIR /app
COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev && useradd --create-home --uid 10001 workspace
COPY backend backend
ENV PATH="/app/.venv/bin:$PATH" PYTHONPATH="/app/backend" DATA_DIR="/app/.data"
RUN mkdir /app/.data && chown workspace:workspace /app/.data
USER workspace
