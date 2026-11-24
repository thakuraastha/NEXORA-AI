FROM docker.io/library/python:3.13.18-slim
RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir fastapi==0.162.0 uvicorn==0.54.0 httpx==0.28.1 pytest==9.2.0 prometheus-client==0.26.0
ENV PYTHONDONTWRITEBYTECODE=1
USER 65534:65534
