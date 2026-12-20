FROM ghcr.io/astral-sh/uv:python3.13-bookworm-slim
WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    python3-dev \
    ca-certificates \
    git \
    && rm -rf /var/lib/apt/lists/*

# aion-broker path dependency (../packages/broker from /app); compose passes it as the `broker` context
COPY --from=broker . /packages/broker

# Copy dependency files
COPY requirements.txt ./
COPY main.py .
COPY src/ ./src/

# Install dependencies using uv
RUN uv pip install --system -r requirements.txt
CMD ["python", "main.py"]
