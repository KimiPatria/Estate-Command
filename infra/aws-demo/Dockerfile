# The app's libraries only. The code is mounted at /app (docker-compose.yml), so
# updating it needs a file copy and a restart, not a rebuild.
FROM python:3.13-slim-bookworm

# libgomp1: lightgbm. msodbcsql18: the SQL Server staging database.
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl gnupg libgomp1 \
 && curl -fsSL https://packages.microsoft.com/keys/microsoft.asc | gpg --dearmor -o /usr/share/keyrings/microsoft-prod.gpg \
 && echo "deb [arch=amd64 signed-by=/usr/share/keyrings/microsoft-prod.gpg] https://packages.microsoft.com/debian/12/prod bookworm main" > /etc/apt/sources.list.d/microsoft.list \
 && apt-get update \
 && ACCEPT_EULA=Y apt-get install -y --no-install-recommends msodbcsql18 unixodbc \
 && rm -rf /var/lib/apt/lists/*

COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

# The table-search embedding model, fetched at build time.
ENV FASTEMBED_CACHE_PATH=/opt/models
RUN python -c "from fastembed import TextEmbedding; list(TextEmbedding(model_name='BAAI/bge-small-en-v1.5').embed(['warm']))" \
 && useradd --uid 10001 --create-home app \
 && chmod -R a+rwX /opt/models

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
USER app
WORKDIR /app
