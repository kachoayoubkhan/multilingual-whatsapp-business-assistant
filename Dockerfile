FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_COMPILE_BYTECODE=1
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir uv==0.13.9
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable --no-python-downloads
COPY alembic.ini ./
COPY migrations ./migrations
COPY scripts ./scripts
RUN useradd --create-home --uid 10001 assistant && chown -R assistant:assistant /app
USER assistant
ENV PATH="/app/.venv/bin:$PATH"
CMD ["uvicorn", "whatsapp_assistant.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
