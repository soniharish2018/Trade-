FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TZ=Asia/Kolkata
WORKDIR /srv

# Dependencies first, so code changes rebuild quickly. The package itself is removed again: the app runs from /srv.
COPY pyproject.toml ./
RUN mkdir app && touch app/__init__.py \
 && pip install --no-cache-dir . \
 && pip uninstall -y index-desk-backend && rm -rf app build *.egg-info

COPY app ./app
COPY migrations ./migrations
RUN useradd --system --uid 10001 desk && chown -R desk /srv
USER desk

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4)"
# One process only: the trading desk keeps each open position in this process. Never add --workers.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]
