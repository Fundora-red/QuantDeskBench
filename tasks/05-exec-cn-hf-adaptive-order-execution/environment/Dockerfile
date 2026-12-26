ARG BASE=python:3.12-slim-bookworm
FROM ${BASE}
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONHASHSEED=0 PYTHONUNBUFFERED=1
USER root
RUN id -u agent >/dev/null 2>&1 || useradd -m -u 1000 -s /bin/bash agent
COPY tools/public_check.py /opt/level2/public_check.py
COPY starter/ /opt/level2-starter/
COPY spec/ /app/spec/
RUN mkdir -p /app/submission /run/validation \
    && chown -R agent:agent /app/submission \
    && chown -R root:root /app/spec \
    && chmod -R a+rX,a-w /opt/level2 /opt/level2-starter /app/spec
WORKDIR /app
USER agent
