FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONHASHSEED=0 OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 NUMEXPR_NUM_THREADS=1 BLIS_NUM_THREADS=1
RUN pip install --no-cache-dir numpy==1.26.4 pandas==2.1.4 pyarrow==14.0.2 scipy==1.11.4 scikit-learn==1.5.2 cvxpy==1.6.5 highspy==1.10.0
ENV PYTHONPATH=/opt/tb-support
RUN install -d -m 0700 /grader /grader/task /tests \
    && install -d -m 0755 /app/policy-work /app/submission /logs/verifier
COPY --chmod=0755 tests/test.sh /tests/test.sh
COPY --chmod=0600 tests/grade.py tests/preflight.py /tests/
COPY environment/tools/ /environment/tools/
COPY tests/_tb_support/ /opt/tb-support/
WORKDIR /app
USER root
