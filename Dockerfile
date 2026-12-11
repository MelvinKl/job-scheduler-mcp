# syntax=docker/dockerfile:1
# Multi-stage: deps in a venv, then a slim runtime image.
FROM python:3.12-slim AS deps
WORKDIR /app
RUN pip install --no-cache-dir uv
COPY pyproject.toml uv.lock README.md ./
COPY src ./src
ENV UV_PROJECT_ENVIRONMENT=/opt/venv
RUN uv sync --frozen --no-dev --no-editable

FROM python:3.12-slim
ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1
COPY --from=deps /opt/venv /opt/venv
ENV HOME=/nonexistent
WORKDIR /app
COPY src ./src
USER 65534
EXPOSE 8080
CMD ["python", "-m", "job_scheduler_mcp"]
