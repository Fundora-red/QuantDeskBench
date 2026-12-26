FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONHASHSEED=0 OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 NUMEXPR_NUM_THREADS=1 BLIS_NUM_THREADS=1
RUN pip install --no-cache-dir numpy==1.26.4 pandas==2.1.4 pyarrow==14.0.2 scipy==1.11.4 scikit-learn==1.5.2 cvxpy==1.6.5 highspy==1.10.0
RUN groupadd --gid 1000 agent \
    && useradd --uid 1000 --gid 1000 --create-home agent \
    && install -d -o agent -g agent /app/submission /app/experiments /data/input_files
COPY --chmod=0755 tools/ /app/tools/
COPY --chmod=0755 starter/ /app/starter/
RUN python -m pip list --format=freeze > /app/tools/dependencies.txt
WORKDIR /app
USER agent
