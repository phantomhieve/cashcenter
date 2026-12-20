FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Install Python runtime dependencies
COPY requirements.txt /app/
RUN pip install --no-cache-dir -r requirements.txt

# Copy Django application source
COPY django /app/django

WORKDIR /app/django

# Collect WhiteNoise-compressed static assets at image build time (zero runtime writes needed)
RUN SECRET_KEY=build-only-placeholder DEBUG=False python manage.py collectstatic --noinput

# Run strictly as unprivileged UID/GID 1000
RUN groupadd -g 1000 app && useradd -u 1000 -g 1000 -s /sbin/nologin -M app \
    && chown -R 1000:1000 /app
USER 1000:1000

EXPOSE 8000

# --no-control-socket + --worker-tmp-dir /tmp keep Gunicorn 25.3 compatible with readOnlyRootFilesystem
CMD ["gunicorn", "--no-control-socket", "--worker-tmp-dir", "/tmp", "--workers", "2", "--worker-class", "gthread", "--threads", "2", "--timeout", "60", "--bind", "0.0.0.0:8000", "--access-logfile", "-", "--error-logfile", "-", "config.wsgi:application"]
