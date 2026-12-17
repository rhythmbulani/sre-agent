# One image for all four services; SERVICE picks which app uvicorn runs.
FROM python:3.11-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY common/ common/
COPY gateway/ gateway/
COPY orders/ orders/
COPY payments/ payments/
COPY inventory/ inventory/
COPY loadgen/ loadgen/
ENV PYTHONUNBUFFERED=1
CMD ["sh", "-c", "exec uvicorn ${SERVICE}.main:app --host 0.0.0.0 --port 8000 --no-access-log"]
