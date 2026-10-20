# BASE_IMAGE is resolved to a digest at build time; record the built image ID.
ARG BASE_IMAGE=python@sha256:392307d22300de8b5986851a12d9176dfc0fc073e65bf6523ebd7dcbeb23564e
FROM ${BASE_IMAGE}
COPY requirements.txt /opt/zagugi/requirements.txt
RUN python -m pip install --no-cache-dir -r /opt/zagugi/requirements.txt
COPY runner.py /opt/zagugi/runner.py
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1
USER 65534:65534
WORKDIR /workspace
