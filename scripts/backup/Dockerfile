FROM hashicorp/vault:2.2.2 AS vault

FROM postgres:16-bookworm

# pg_dump/psql 16 from the base image; vault CLI from the official image; python3
# with boto3 for S3 upload/mirror; mysql client for the KFP metadata dump.
COPY --from=vault /bin/vault /usr/local/bin/vault
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        default-mysql-client \
        gzip \
        python3 \
        python3-boto3 \
        sqlite3 \
        tar \
    && rm -rf /var/lib/apt/lists/* \
    && (getent group 10001 >/dev/null || groupadd -g 10001 velurabackup) \
    && (getent passwd 10001 >/dev/null || useradd -u 10001 -g 10001 -m -s /usr/sbin/nologin velurabackup)

COPY s3.py backup.sh mlflow_backup.sh vault_backup.sh vault_unseal.sh /opt/backup/
RUN chmod 0755 /opt/backup/*.sh /opt/backup/s3.py

USER 10001:10001
WORKDIR /tmp
ENV HOME=/tmp
