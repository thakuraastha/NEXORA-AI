FROM python:3.13.18-slim@sha256:76baad6037690d6e8c4397fbcaef17bca6f19eecef822b708fe8fa3417d30bb5
RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir fastapi==0.162.0 uvicorn==0.54.0 httpx==0.28.1 pytest==9.2.0 prometheus-client==0.26.0 && python -m pip uninstall -y pip && python -c "import shutil, sysconfig; shutil.rmtree(sysconfig.get_path('stdlib') + '/ensurepip', ignore_errors=True)"
ENV PYTHONDONTWRITEBYTECODE=1
USER 65534:65534
