FROM python:3.12-slim
RUN pip install --no-cache-dir 'httpx==0.29.0' 'mcp==1.30.0'
COPY runner.py /opt/runner/runner.py
USER nobody
ENTRYPOINT ["python", "/opt/runner/runner.py"]
