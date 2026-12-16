# Sandbox image for generated integrations and the mock API server.
# Dependencies are installed at build time; containers run with no internet access,
# a read-only filesystem, no Linux capabilities and a non-root user.
FROM python:3.11-slim

ARG HTTPX_SPEC
ARG PYTEST_SPEC
RUN pip install --no-cache-dir --disable-pip-version-check "${HTTPX_SPEC}" "${PYTEST_SPEC}" \
    && useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin sandbox

COPY mock_server.py /opt/studio/mock_server.py

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp
USER 10001:10001
WORKDIR /work
