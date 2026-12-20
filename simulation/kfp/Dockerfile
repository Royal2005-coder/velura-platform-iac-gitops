FROM python:3.12-slim

RUN pip install --no-cache-dir \
    pandas==2.2.3 \
    pyarrow==18.1.0 \
    boto3==1.35.99 \
    scikit-learn==1.6.1 \
    xgboost==2.1.3 \
    mlflow-skinny==2.22.0 \
    kfp==2.14.6 \
    redis==5.0.8 \
    psycopg2-binary==2.9.10

COPY banking_ml /opt/ml/banking_ml

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/opt/ml \
    MLFLOW_TRACKING_URI=http://mlflow:5000
