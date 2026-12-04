FROM node:24-bookworm-slim AS frontend

WORKDIR /build
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /workspace/backend
COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/ ./
COPY docs/ed-01/integration-v1.schema.json /workspace/docs/ed-01/
COPY docs/ed-01/actor-preview-v2.schema.json /workspace/docs/ed-01/
COPY docs/ed-01/retention-repair-v1.schema.json /workspace/docs/ed-01/
COPY docs/ed-01/retention-repair-v2.schema.json /workspace/docs/ed-01/
COPY --from=frontend /build/dist /workspace/frontend/dist
