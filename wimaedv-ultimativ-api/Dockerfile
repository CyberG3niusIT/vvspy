FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv/wimaedv-vvs
COPY pyproject.toml ./
COPY app ./app
RUN pip install --no-cache-dir . && mkdir -p /data
ENV GTFS_ZIP=/data/gtfs.zip STATIC_DB=/data/vvs_static.sqlite3 HISTORY_DB=/data/vvs_history.sqlite3
EXPOSE 8088
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8088/ready', timeout=3).read()"
CMD ["uvicorn","app.main:app","--host","0.0.0.0","--port","8088","--workers","1"]
