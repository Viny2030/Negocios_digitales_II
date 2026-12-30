FROM python:3.11-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY docs ./docs

# Sin privilegios de root. /app es suyo porque el SQLite por default se crea ahí.
RUN useradd --system --uid 10001 app && chown app /app
USER app

EXPOSE 8000

# Forma "shell" (no exec/JSON array) a propósito: así se expande la
# variable de entorno. Railway (y la mayoría de los PaaS) inyectan PORT
# dinámicamente; si el contenedor no escucha en ese puerto, el healthcheck
# falla y el deploy nunca queda "healthy". El fallback ${PORT:-8000} deja
# `docker run`/`docker compose` locales funcionando igual que antes.
# --no-proxy-headers: X-Forwarded-For lo puede inventar cualquiera; la IP real
# sale de X-Real-IP (ver app/core/rate_limit.py). `exec` deja a uvicorn como PID 1 para que reciba
# el SIGTERM del redeploy y apague el scheduler prolijamente.
CMD exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --no-proxy-headers
