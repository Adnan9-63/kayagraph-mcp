FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HF_HUB_DISABLE_XET=1 \
    UV_TORCH_BACKEND=cpu

RUN apt-get update && apt-get install -y --no-install-recommends \
    libgomp1 \
    libglib2.0-0 \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.13.12 /uv /uvx /bin/

WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY src ./src
COPY db ./db
COPY data ./data
COPY scripts ./scripts

RUN groupadd --system kayagraph \
    && useradd --system --gid kayagraph --create-home kayagraph \
    && mkdir -p /app/.cache/parsed /app/.cache/uploads /home/kayagraph/.cache/huggingface \
    && chown -R kayagraph:kayagraph /app/.cache /home/kayagraph

USER kayagraph
EXPOSE 8000

CMD [".venv/bin/uvicorn", "src.api_bridge:app", "--host", "0.0.0.0", "--port", "8000"]
