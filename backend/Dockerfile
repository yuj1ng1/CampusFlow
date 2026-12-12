FROM python:3.11-slim-bookworm

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1

WORKDIR /srv/campusflow
COPY backend/requirements.txt ./backend/requirements.txt
ARG PIP_INDEX_URL=https://pypi.org/simple
RUN python -m pip install --no-cache-dir -r backend/requirements.txt
COPY backend/__init__.py ./backend/
COPY backend/app/ ./backend/app/
COPY scripts/__init__.py scripts/seed_mock_data.py scripts/import_sample_docs.py ./scripts/
COPY scripts/run_eval.py scripts/import_local_corpus.py ./scripts/
COPY data/eval_dataset.json data/eval_dataset_real.json ./data/
COPY data/sample_docs/ ./data/sample_docs/
RUN install -d -m 0750 -o 10001 -g 10001 /srv/campusflow/data/uploads

USER 10001:10001
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "backend.app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
