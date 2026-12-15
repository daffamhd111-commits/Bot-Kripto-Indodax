# Reproducible paper/production image. Tidak memuat .env, data, atau kunci API.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    BOT_ENV=production

WORKDIR /app

COPY pyproject.toml README.md ./
COPY src ./src
COPY config ./config

RUN python -m pip install --upgrade pip && python -m pip install .

RUN useradd --create-home --uid 10001 bot \
    && mkdir -p /app/data /app/logs \
    && chown -R bot:bot /app
USER bot

VOLUME ["/app/data", "/app/logs"]

# Health check baca-saja; heartbeat wajib karena container harus benar-benar berputar.
# Mulai longgar agar putaran pertama (loop 60 detik) sempat menulis heartbeat.
HEALTHCHECK --interval=30s --timeout=10s --start-period=120s --retries=3 \
    CMD ["python", "-m", "botkripto", "health", "--require-heartbeat"]

# Default aman: konfigurasi produksi menetapkan paper; live tetap butuh --i-understand.
ENTRYPOINT ["python", "-m", "botkripto", "run"]
