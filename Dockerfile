# Dockerfile optimizado para Producción (Hostinger VPS & Cloud)
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PORT=8095 \
    TZ=America/Guayaquil

WORKDIR /app

# Herramientas mínimas de sistema (curl, tzdata Ecuador UTC-5 y libs C para Sentinel/GDAL/sklearn)
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    tzdata \
    libexpat1 \
    libgomp1 \
    && ln -snf /usr/share/zoneinfo/America/Guayaquil /etc/localtime \
    && echo "America/Guayaquil" > /etc/timezone \
    && rm -rf /var/lib/apt/lists/*

# Instalar requerimientos de Python mediante ruedas binarias precompiladas
COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r requirements.txt

# Copiar el código de la aplicación
COPY . .

# Exponer el puerto de producción (8095 por defecto)
EXPOSE 8095

# Iniciar la aplicación Flask mediante Gunicorn con --preload, pool post_fork limpio, workers optimizados y keep-alive
CMD exec gunicorn -c gunicorn.conf.py "run:app"
