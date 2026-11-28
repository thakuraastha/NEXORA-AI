FROM python:3.13.18-slim@sha256:76baad6037690d6e8c4397fbcaef17bca6f19eecef822b708fe8fa3417d30bb5
RUN apt-get update && apt-get upgrade -y && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.lock .
# CPU-only torch first: the default PyPI wheel on Linux pulls several GB of CUDA libraries.
RUN pip install --no-cache-dir torch==2.15.0 --index-url https://download.pytorch.org/whl/cpu && pip install --no-cache-dir -r requirements.lock && useradd --uid 10001 --create-home nexora && python -m pip uninstall -y pip && python -c "import shutil, sysconfig; shutil.rmtree(sysconfig.get_path('stdlib') + '/ensurepip', ignore_errors=True)"
COPY backend ./backend
COPY rag ./rag
COPY templates ./templates
COPY knowledge_base ./knowledge_base
COPY scripts ./scripts
COPY .github ./.github
COPY kubernetes ./kubernetes
COPY migrations ./migrations
COPY docs ./docs
RUN mkdir data && chown -R 10001:10001 /app/data
USER 10001
EXPOSE 8000
CMD ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000"]
