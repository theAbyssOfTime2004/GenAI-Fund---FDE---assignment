# GenAI Fund outreach workspace (hosted mode). Data lives in the /data volume.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    APP_MODE=hosted APP_DATA_DIR=/data HOST=0.0.0.0 PORT=3000 FORWARDED_ALLOW_IPS=*

WORKDIR /app
COPY requirements-lock.txt requirements-chat.txt ./
RUN pip install -r requirements-lock.txt \
    # Optional: decodes plain Chat history so replies after a message request show up.
    && (pip install -r requirements-chat.txt || echo "Chat SDK unavailable; Direct Messages history still works")

COPY app ./app
COPY migrations ./migrations
COPY scripts ./scripts
COPY alembic.ini run.py send_ledger.py ./

RUN useradd --create-home --uid 10001 outreach && mkdir -p /data && chown outreach /data
USER outreach
VOLUME ["/data"]
EXPOSE 3000
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:3000/health')"
CMD ["python", "run.py"]
