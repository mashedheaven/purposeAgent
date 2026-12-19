# syntax=docker/dockerfile:1
# One image for everything: virtual devices, the API + dashboard, the MCP servers and the eval harness.

FROM node:22-alpine AS dashboard
WORKDIR /app/dashboard
COPY dashboard/package.json dashboard/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY dashboard/ ./
RUN npm run build

FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 LABPILOT_DASHBOARD=/app/dashboard/dist
WORKDIR /app
COPY pyproject.toml README.md ./
COPY labpilot ./labpilot
RUN pip install --no-cache-dir -e ".[ollama]"
COPY --from=dashboard /app/dashboard/dist ./dashboard/dist
RUN useradd --create-home lab && mkdir -p /app/data && chown lab /app/data
USER lab
EXPOSE 8080 8000
CMD ["labpilot", "serve", "--host", "0.0.0.0", "--port", "8080"]
