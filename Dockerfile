FROM docker.io/library/node:24-bookworm-slim@sha256:873f586f3794f52281bd039bf02c048a0be08fde619338f9941bad1eb6b34530 AS javascript
FROM python:3.13.18-slim@sha256:76baad6037690d6e8c4397fbcaef17bca6f19eecef822b708fe8fa3417d30bb5
# node --check parses generated browser JavaScript during generation; it never executes it. Without node the
# check records an error finding ("JavaScript not checked: node missing") that blocks approval.
COPY --from=javascript /usr/local/bin/node /usr/local/bin/node
ARG DEBIAN_SNAPSHOT=20261215T000000Z
RUN sed -i -e "s|http://deb.debian.org/debian-security|https://snapshot.debian.org/archive/debian-security/${DEBIAN_SNAPSHOT}|g" -e "s|http://deb.debian.org/debian|https://snapshot.debian.org/archive/debian/${DEBIAN_SNAPSHOT}|g" /etc/apt/sources.list.d/debian.sources
RUN apt-get -o Acquire::Check-Valid-Until=false update && apt-get upgrade -y && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.lock requirements-torch-cpu.lock requirements-ci.lock ./
# CPU-only torch first: the default PyPI wheel on Linux pulls several GB of CUDA libraries.
RUN pip install --no-cache-dir --no-deps --require-hashes -r requirements-torch-cpu.lock --index-url https://download.pytorch.org/whl/cpu && pip install --no-cache-dir --require-hashes -r requirements.lock && pip check && useradd --uid 10001 --create-home nexora && python -m pip uninstall -y pip && python -c "import shutil, sysconfig; shutil.rmtree(sysconfig.get_path('stdlib') + '/ensurepip', ignore_errors=True)"
COPY backend ./backend
COPY rag ./rag
COPY templates ./templates
COPY knowledge_base ./knowledge_base
COPY scripts ./scripts
COPY .github ./.github
COPY kubernetes ./kubernetes
COPY migrations ./migrations
COPY deploy/terraform/*.tf ./deploy/terraform/
COPY docs ./docs
RUN mkdir data && chown -R 10001:10001 /app/data
USER 10001
EXPOSE 8000
CMD ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000"]
