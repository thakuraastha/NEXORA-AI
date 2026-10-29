FROM python:3.13.12-slim@sha256:f1927c75e81efd1e091dbd64b6c0ecaa5630b38635a3d1c04034ac636e1f94c8
RUN pip install --no-cache-dir fastapi==0.162.0 httpx==0.28.1 pytest==9.2.0 prometheus-client==0.26.0
ENV PYTHONDONTWRITEBYTECODE=1
USER 65534:65534
