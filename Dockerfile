# The command-line app in a container. The database runs in its own container (docker-compose.yml).
#   docker compose run --rm app list
FROM python:3.14-slim

# No .pyc files, and output appears right away in the logs.
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONIOENCODING=utf-8

WORKDIR /app

# Dependencies first: this layer is reused while only the code changes.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app/ app/
COPY scripts/ scripts/

# Never run as root inside the container.
RUN useradd --create-home appuser
USER appuser

# Secrets are not copied into the image: they come from .env when the container starts.
ENTRYPOINT ["python", "-m", "app.cli"]
CMD ["--help"]
