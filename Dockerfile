FROM node:26-alpine AS frontend
WORKDIR /build/frontend
COPY frontend/package*.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.14-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY pyproject.toml README.md ./
COPY src/ ./src/
COPY docs/alloggiati-web/ ./docs/alloggiati-web/
RUN python -m venv /app/.venv \
    && /app/.venv/bin/python -m pip install --no-cache-dir .
COPY --from=frontend /build/frontend/dist ./frontend/dist
EXPOSE 9090 9091
CMD ["/app/.venv/bin/provider-lab"]
