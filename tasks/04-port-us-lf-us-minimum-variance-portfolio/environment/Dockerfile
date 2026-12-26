FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONHASHSEED=0 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt
WORKDIR /app
COPY framework/ /app/framework/
COPY starter/ /app/starter/
COPY spec/ /app/spec/
RUN useradd -m -u 1000 agent && mkdir /app/submission && chown agent /app/submission && chmod -R a+rX,a-w /app/spec /app/framework
USER agent
