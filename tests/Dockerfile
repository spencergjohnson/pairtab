FROM pairtab/orchestrator:latest
COPY mcp/pyproject.toml /tmp/mcp/pyproject.toml
RUN pip install --no-cache-dir pytest==9.2.0 pytest-asyncio==1.4.1.post1 ruff==0.17.6 ty==1.2.0 mitmproxy==11.0.2 \
 && python -c "import tomllib; print('\n'.join(tomllib.load(open('/tmp/mcp/pyproject.toml', 'rb'))['project']['dependencies']))" \
    > /tmp/mcp/requirements.txt \
 && pip install --no-cache-dir -r /tmp/mcp/requirements.txt
ENTRYPOINT []
