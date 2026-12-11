FROM python:3.12-slim
RUN pip install --no-cache-dir httpx mcp
COPY runner.py /opt/runner/runner.py
USER nobody
ENTRYPOINT ["python", "/opt/runner/runner.py"]
