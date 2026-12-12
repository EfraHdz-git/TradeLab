# One image for the Signal Analyst API and the instrument watchers (different commands in compose).
FROM python:3.11-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 ACCEPT_EULA=Y
RUN apt-get update && apt-get install -y --no-install-recommends curl gnupg ca-certificates \
 && curl -fsSL https://packages.microsoft.com/keys/microsoft.asc | gpg --dearmor -o /usr/share/keyrings/microsoft.gpg \
 && echo "deb [arch=amd64 signed-by=/usr/share/keyrings/microsoft.gpg] https://packages.microsoft.com/debian/12/prod bookworm main" > /etc/apt/sources.list.d/mssql.list \
 && curl -fsSL https://deb.nodesource.com/setup_22.x | bash - \
 && apt-get install -y --no-install-recommends msodbcsql18 unixodbc nodejs \
 && npm install -g @anthropic-ai/claude-code@2.1.101 && npm cache clean --force \
 && apt-get purge -y gnupg && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.lock .
RUN pip install --no-cache-dir -r requirements.lock
COPY src ./src
COPY CLAUDE*.md ./
RUN useradd -u 10001 -m app && chown app /app
USER app
ENV HOME=/home/app
EXPOSE 5030
CMD ["uvicorn", "src.main:app", "--host", "0.0.0.0", "--port", "5030", "--log-level", "info"]
