# Minimal submitter image for the weekly velura-bank-fraud-train CronJob: only the
# kfp SDK 2.14.6 + kfp-kubernetes is needed to compile and submit the
# pipeline. Pipeline steps still run on ghcr.io/royal2005-coder/banking-ml-train.
FROM python:3.12-slim

RUN pip install --no-cache-dir kfp==2.14.6 kfp-kubernetes==2.14.6 \
    && useradd -u 10001 -m -s /usr/sbin/nologin kfpsubmit

USER 10001:10001
WORKDIR /tmp
ENV HOME=/tmp PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
