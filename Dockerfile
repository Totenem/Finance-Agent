FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY pyproject.toml ./
COPY src ./src
RUN pip install -e ".[dev]"

COPY tests ./tests

RUN mkdir -p /app/data /app/exports

HEALTHCHECK --interval=60s --timeout=10s --start-period=30s --retries=3 \
  CMD python -m finagent.main health || exit 1

CMD ["python", "-m", "finagent.main", "run"]
