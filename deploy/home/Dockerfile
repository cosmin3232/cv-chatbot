# The public backend as a container; started by compose.yaml in this folder.
# Build context: backend/, limited by backend/.dockerignore to the code.
FROM python:3.14-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /srv/backend
COPY pyproject.toml ./
COPY app ./app
# Editable, so the app finds data/ and storage/ beside it, as it does outside a container.
RUN pip install -e . && useradd --uid 10001 --no-create-home backend
USER backend
EXPOSE 8000

# The one site allowed to call the API is PUBLIC_FRONTEND_ORIGIN, as with start-backend.ps1.
# Access logging is off so visitor addresses are not kept in the log.
CMD ["sh", "-c", "FRONTEND_ORIGIN=\"${PUBLIC_FRONTEND_ORIGIN:?Set PUBLIC_FRONTEND_ORIGIN=https://your-site in backend/.env first.}\" exec python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --no-access-log"]
