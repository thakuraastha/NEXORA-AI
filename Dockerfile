FROM python:3.13.12-slim@sha256:f1927c75e81efd1e091dbd64b6c0ecaa5630b38635a3d1c04034ac636e1f94c8
WORKDIR /app
COPY requirements.lock .
RUN pip install --no-cache-dir -r requirements.lock && useradd --uid 10001 --create-home nexora
COPY backend ./backend
COPY rag ./rag
COPY templates ./templates
COPY knowledge_base ./knowledge_base
COPY scripts ./scripts
COPY .github ./.github
COPY kubernetes ./kubernetes
RUN mkdir data && chown -R 10001:10001 /app/data
USER 10001
EXPOSE 8000
CMD ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000"]
