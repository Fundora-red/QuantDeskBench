ARG BASE=python:3.12-slim-bookworm
FROM ${BASE}
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONHASHSEED=0 PYTHONUNBUFFERED=1
USER root
RUN useradd -m -u 1000 -s /bin/bash agent
COPY tools/ /opt/orderflow/
RUN mkdir -p /app/submission && chown -R agent:agent /app/submission && chmod -R a+rX,a-w /opt/orderflow
WORKDIR /app
USER agent
