FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONHASHSEED=0 PYTHONUNBUFFERED=1
RUN groupadd --gid 10000 solver && useradd --uid 10000 --gid 10000 --create-home solver \
    && mkdir -p /app/submission && chown 10000:10000 /app /app/submission
WORKDIR /app
USER 10000:10000
