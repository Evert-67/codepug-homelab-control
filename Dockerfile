FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY hub /app/hub
RUN useradd --system --uid 10001 --home /nonexistent --shell /usr/sbin/nologin cpuser && \
    mkdir -p /data && chown -R 10001:10001 /data /app
USER 10001:10001
EXPOSE 8780
HEALTHCHECK --interval=30s --timeout=4s --retries=3 CMD python -c 'from urllib.request import urlopen; urlopen("http://127.0.0.1:8780/healthz",timeout=3)'
CMD ["python", "-m", "hub.server"]
