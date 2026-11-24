FROM docker.io/library/node:24-bookworm-slim@sha256:221646a62126710eec41d5acdb3e220ce1f16fa0a5ae223ebe339853a78b4824 AS javascript
FROM docker.io/library/python:3.13.18-slim@sha256:76baad6037690d6e8c4397fbcaef17bca6f19eecef822b708fe8fa3417d30bb5
RUN apt-get update && apt-get upgrade -y && apt-get install -y --no-install-recommends libstdc++6 && rm -rf /var/lib/apt/lists/*
COPY --from=javascript /usr/local/bin/node /usr/local/bin/node
RUN node --version && pip install --no-cache-dir fastapi==0.162.0 uvicorn==0.54.0 httpx==0.28.1 pytest==9.2.0 prometheus-client==0.26.0 && python -m pip uninstall -y pip
ENV PYTHONDONTWRITEBYTECODE=1
USER 65534:65534
