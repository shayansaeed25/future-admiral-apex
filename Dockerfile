FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONPATH=/app/src STATE_DIR=/data
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY src ./src
COPY config ./config
RUN useradd -m bot && mkdir /data && chown bot /data
USER bot
VOLUME /data
EXPOSE 43123
HEALTHCHECK --interval=30s --timeout=5s --retries=3 CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:43123/api/health',timeout=4).status==200 else 1)" || exit 1
CMD ["python", "-m", "unified", "loop", "--every", "30"]
