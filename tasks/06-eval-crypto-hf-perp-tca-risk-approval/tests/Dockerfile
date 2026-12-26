FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONHASHSEED=0 PYTHONUNBUFFERED=1
RUN mkdir -p /app/submission /data/input_files /candidate-root/usr /candidate-root/lib /candidate-root/etc /candidate-root/tmp \
    && chmod 1777 /candidate-root/tmp \
    && cp -a /usr/local /usr/lib /candidate-root/usr/ \
    && if [ -f /etc/ld.so.cache ]; then cp -a /etc/ld.so.cache /candidate-root/etc/; fi \
    && if [ -d /usr/lib64 ]; then cp -a /usr/lib64 /candidate-root/usr/; fi \
    && cp -a /lib/. /candidate-root/lib/ \
    && if [ -L /lib64 ]; then cp -a /lib64 /candidate-root/lib64; fi \
    && groupadd --gid 10000 solver \
    && useradd --uid 10000 --gid 10000 --create-home solver \
    && chown 10000:10000 /app /app/submission
COPY data/public/spec/approval_rules.py data/public/spec/report_checks.py /data/public/spec/
COPY tests/ /tests/
RUN mkdir -p /logs/verifier && chmod -R go-rwx /tests && chmod 755 /tests/test.sh
WORKDIR /tests
USER root
