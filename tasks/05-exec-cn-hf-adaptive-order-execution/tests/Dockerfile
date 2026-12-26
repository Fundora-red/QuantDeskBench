ARG BASE=python:3.12-slim-bookworm
FROM ${BASE} AS jail
FROM ${BASE}
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONHASHSEED=0 PYTHONUNBUFFERED=1
USER root
COPY --from=jail /usr/local /sandbox/usr/local
COPY --from=jail /usr/lib /sandbox/usr/lib
COPY --from=jail /lib /sandbox/lib
RUN mkdir -p /sandbox/lib64 /sandbox/lib \
    && if [ -e /lib/x86_64-linux-gnu/ld-linux-x86-64.so.2 ]; then ln -sf /lib/x86_64-linux-gnu/ld-linux-x86-64.so.2 /sandbox/lib64/ld-linux-x86-64.so.2; fi \
    && if [ -e /lib/aarch64-linux-gnu/ld-linux-aarch64.so.1 ]; then ln -sf /lib/aarch64-linux-gnu/ld-linux-aarch64.so.1 /sandbox/lib/ld-linux-aarch64.so.1; fi
COPY tools/ /opt/level2/
COPY tools/ /sandbox/opt/level2/
COPY tools/worker.py /sandbox/worker.py
RUN mkdir -p /sandbox/public_train /sandbox/public_validation
COPY . /tests/
RUN mkdir -p /sandbox/jobs /logs/verifier /app/submission \
    && chmod -R u+rwX,go-rwx /tests /logs/verifier \
    && chmod -R a+rX,go-w /opt/level2 /sandbox/opt/level2 /sandbox/public_train /sandbox/public_validation \
    && chmod 0444 /sandbox/worker.py \
    && chmod 0755 /sandbox /sandbox/opt /sandbox/jobs
WORKDIR /app
ENTRYPOINT []
CMD ["bash", "/tests/test.sh"]
