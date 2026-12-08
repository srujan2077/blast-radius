FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    build-essential \
    gcc \
    g++ \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY pyproject.toml README.md ./
COPY stis ./stis
COPY prompts ./prompts

RUN pip install --no-cache-dir -e .

EXPOSE 8000

CMD ["stis", "serve-webhook", "--port", "8000"]
