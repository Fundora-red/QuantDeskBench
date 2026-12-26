FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONHASHSEED=0 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
COPY environment/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt
WORKDIR /app
RUN useradd -m -s /usr/sbin/nologin canduser
COPY tests/ /tests/
RUN mkdir -p /logs/verifier /grader && chmod 700 /logs/verifier /grader && chmod 600 /tests/scoring_anchors.json && chmod 755 /tests/worker_runner.py
