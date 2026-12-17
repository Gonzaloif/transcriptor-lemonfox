FROM python:3.11-slim

RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

ENV DATA_DIR=/data
EXPOSE 8000

# Un solo proceso (la cola vive en él) con varios hilos: mientras un audio largo
# se procesa en segundo plano, los demás pueden subir y consultar sin esperar.
CMD ["gunicorn", "--bind", "0.0.0.0:8000", "--timeout", "600", "--worker-class", "gthread", "--workers", "1", "--threads", "16", "server:app"]
