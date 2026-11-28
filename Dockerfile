# Multi-stage Dockerfile for Intelligent ML Studio on Antideploy

# Stage 1: Build Frontend Assets
FROM node:20-slim AS frontend-builder
WORKDIR /build/apps/frontend

COPY apps/frontend/package.json apps/frontend/package-lock.json ./
RUN npm ci

COPY apps/frontend ./
RUN npm run build

# Stage 2: Production Python Runtime
FROM python:3.11-slim
WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    build-essential \
    libpq-dev \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Install python dependencies
COPY apps/backend/requirements.txt apps/backend/requirements.lock* ./apps/backend/
RUN if [ -f apps/backend/requirements.lock ]; then pip install --no-cache-dir -r apps/backend/requirements.lock; else pip install --no-cache-dir -r apps/backend/requirements.txt; fi

# Copy application source
COPY . .

# Copy built frontend assets from stage 1 into apps/frontend/dist
COPY --from=frontend-builder /build/apps/frontend/dist ./apps/frontend/dist

RUN chmod +x ./start.sh || true

ENV PORT=8000
ENV PYTHONPATH=/app/apps/backend
EXPOSE 8000

CMD ["./start.sh"]
