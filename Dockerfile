FROM python:3.15-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY tvmaze_provider/ ./tvmaze_provider/
COPY wsgi.py .
# The repair script, for docker exec (see the README).
COPY tools/ ./tools/

RUN useradd --create-home --uid 1000 tvmaze \
 && mkdir /data && chown tvmaze:tvmaze /data
# Only used when TVMAZE_CACHE_FILE points here (/data/cache.db). Owned by
# tvmaze so a named volume mounted on it is writable without a chown.
USER tvmaze

# 8082, so this can run alongside providers on 8080 and 8081.
EXPOSE 8082

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8082/health',timeout=3).status==200 else 1)"

# One worker, many threads - deliberately.
#
# The response cache, the single-flight lock and the rate-limit pacer all
# live in process memory. A second worker means a second cache and a
# second pacer, so the two together could go over TVmaze's per-IP limit
# while each thinks it is under it.
#
# This is pure I/O waiting on one upstream for a single Plex server, so
# threads cover the concurrency.
CMD ["gunicorn", "--bind", "0.0.0.0:8082", "--workers", "1", "--threads", "8", \
     "--access-logfile", "-", "wsgi:app"]
