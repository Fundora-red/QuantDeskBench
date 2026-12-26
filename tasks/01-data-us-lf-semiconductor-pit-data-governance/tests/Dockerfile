FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONHASHSEED=0 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 NUMEXPR_NUM_THREADS=1
RUN pip install --no-cache-dir numpy==1.26.4 pandas==2.1.4 pyarrow==14.0.2 scipy==1.11.4 scikit-learn==1.5.2
RUN groupadd --gid 10000 solver && useradd --uid 10000 --gid 10000 --create-home solver \
    && mkdir -p /app/submission /data/input_files /logs/verifier /tests \
    && chown 10000:10000 /app /app/submission
COPY tests/ /tests/
RUN chmod 755 /tests/test.sh
WORKDIR /app
USER root
