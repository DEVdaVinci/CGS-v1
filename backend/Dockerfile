FROM node:24-bookworm-slim@sha256:115c0283a4266dd3efe6c0cd3841738842d8fd66fb8b4fd2eebbaee2ff7d27b8 AS frontend

WORKDIR /build
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.14-slim@sha256:a7fb1e634c4a578f9e0bd6327f11a3cde11b7a9395f48e24360c0988bcc5c2bc

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /workspace/backend
COPY backend/requirements-docker.lock .
RUN pip install --no-cache-dir --require-hashes -r requirements-docker.lock
COPY backend/ ./
COPY docs/ed-01/integration-v1.schema.json /workspace/docs/ed-01/
COPY docs/ed-01/actor-preview-v2.schema.json /workspace/docs/ed-01/
COPY docs/ed-01/retention-repair-v1.schema.json /workspace/docs/ed-01/
COPY docs/ed-01/retention-repair-v2.schema.json /workspace/docs/ed-01/
COPY --from=frontend /build/dist /workspace/frontend/dist
