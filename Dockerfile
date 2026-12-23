FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    WATCHER_CONFIG=/app/config/settings.yaml \
    WATCHER_DATA_DIR=/data WATCHER_LOG_DIR=/logs WATCHER_BACKUP_DIR=/backups

WORKDIR /app
COPY requirements.lock ./
RUN pip install --no-cache-dir -r requirements.lock
COPY watcher ./watcher
COPY config ./config

# A fixed uid, so that file ownership is the same on every host.
RUN useradd --uid 10001 --no-create-home watcher \
 && mkdir -p /data /logs /backups && chown watcher /data /logs /backups
USER watcher

ENTRYPOINT ["python", "-m", "watcher"]
CMD ["serve"]
