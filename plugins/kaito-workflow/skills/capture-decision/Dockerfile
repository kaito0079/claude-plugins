FROM python:3.13-alpine

# Use the caller's package index when it is set (e.g. a security proxy).
ARG PIP_INDEX_URL
RUN apk add --no-cache git \
    && git config --system --add safe.directory '*' \
    && pip install --no-cache-dir janome==0.5.3

COPY scan-outgoing.py /app/scan-outgoing.py
ENTRYPOINT ["python", "/app/scan-outgoing.py"]
