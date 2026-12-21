# Emits Velura lakehouse lineage, Kafka topics and the MLflow model into DataHub GMS.
# Pure Python standard library: the GMS REST API takes JSON MetadataChangeProposals,
# so no DataHub SDK or token is needed (DataHub auth is off; SSO is at oauth2-proxy).
# Build context: scripts/datahub-sync. Image: ghcr.io/royal2005-coder/velura-datahub-sync:1.0.3
FROM python:3.12-slim

RUN useradd -u 10001 -m -s /usr/sbin/nologin dhsync \
    && mkdir -p /app /data \
    && chown 10001:10001 /data

WORKDIR /app
COPY sync.py /app/sync.py
USER 10001:10001

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/tmp
CMD ["python", "-B", "/app/sync.py"]
