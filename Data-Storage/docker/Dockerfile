FROM ghcr.io/astral-sh/uv:python3.13-bookworm-slim
WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    wget \
    unzip \
    build-essential \
    python3-dev \
    librdkafka-dev \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Install dependencies using uv
COPY pyproject.toml ./
COPY uv.lock ./
RUN uv sync --no-install-project

COPY src/ ./src/
COPY main.py .

COPY . .

CMD ["uv", "run", "--no-project", "uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "8"]
