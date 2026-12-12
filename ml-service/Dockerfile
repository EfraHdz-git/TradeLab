FROM python:3.9-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 ACCEPT_EULA=Y
RUN apt-get update && apt-get install -y --no-install-recommends curl gnupg ca-certificates libgomp1 \
 && curl -fsSL https://packages.microsoft.com/keys/microsoft.asc | gpg --dearmor -o /usr/share/keyrings/microsoft.gpg \
 && echo "deb [arch=amd64 signed-by=/usr/share/keyrings/microsoft.gpg] https://packages.microsoft.com/debian/12/prod bookworm main" > /etc/apt/sources.list.d/mssql.list \
 && apt-get update && apt-get install -y --no-install-recommends msodbcsql18 unixodbc \
 && apt-get purge -y gnupg && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.lock .
RUN pip install --no-cache-dir --no-deps -r requirements.lock
COPY app ./app
COPY run.py .
# Trained models are private artifacts: mounted read-only at /models on the box.
ENV MODEL_DIR=/models ML_SERVICE_PORT=5020
RUN useradd -u 10001 -m app && mkdir -p /models && chown app /models
USER app
EXPOSE 5020
CMD ["python", "run.py"]
