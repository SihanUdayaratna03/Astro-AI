FROM python:3.14-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_PROJECT_ENVIRONMENT=/opt/venv \
    HF_HOME=/opt/hf PATH=/opt/venv/bin:$PATH

WORKDIR /srv
COPY pyproject.toml uv.lock README.md ./
RUN pip install --no-cache-dir uv \
 && uv sync --frozen --no-dev --no-install-project --no-cache

# Put the embedding model in the image, so a restart never has to download it.
RUN python -c "from sentence_transformers import SentenceTransformer; SentenceTransformer('all-MiniLM-L6-v2')" \
 && chmod -R a+rX /opt/hf
ENV HF_HUB_OFFLINE=1

COPY app ./app

# Run as an ordinary user. Only /data is writable.
RUN useradd --uid 10001 --no-create-home astro && mkdir -p /data && chown astro /data
USER astro
ENV HOME=/tmp AUTH_DB_PATH=/data/auth.db JOBS_FILE=/data/jobs.json UPLOAD_DIR=/data/uploads

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
