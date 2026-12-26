ARG BASE=python:3.12-slim-bookworm
FROM ${BASE} AS jail
FROM ${BASE}
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONHASHSEED=0 PYTHONUNBUFFERED=1
COPY --from=jail /usr/local /sandbox/usr/local
COPY --from=jail /usr/lib /sandbox/usr/lib
COPY --from=jail /lib /sandbox/lib
RUN if [ -e /lib/x86_64-linux-gnu/ld-linux-x86-64.so.2 ]; then \
      mkdir -p /sandbox/lib64 && ln -sf /lib/x86_64-linux-gnu/ld-linux-x86-64.so.2 /sandbox/lib64/ld-linux-x86-64.so.2; \
    elif [ -e /lib/aarch64-linux-gnu/ld-linux-aarch64.so.1 ]; then \
      ln -sf /lib/aarch64-linux-gnu/ld-linux-aarch64.so.1 /sandbox/lib/ld-linux-aarch64.so.1; \
    fi
COPY environment/tools/ /opt/orderflow/
COPY environment/tools/worker.py /sandbox/worker.py
COPY tests/ /tests/
RUN mkdir -p /sandbox/public_train /tests/public_validation
RUN mkdir -p /sandbox/jobs /logs/verifier /app/submission \
    && chmod -R u+rwX,go-rwx /tests /logs/verifier \
    && chmod -R a+rX,go-w /opt/orderflow /sandbox/public_train \
    && chmod 0444 /sandbox/worker.py \
    && chmod 755 /sandbox /sandbox/jobs
WORKDIR /app
ENTRYPOINT []
CMD ["bash", "/tests/test.sh"]
