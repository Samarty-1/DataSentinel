# DataSentinel container image (phase 11): the CLI, the API and the built dashboard.
#   docker build -t datasentinel:0.1.0 .
# Runs as an unprivileged user. Configure it with DS_* environment variables (core/config.py).

FROM node:22-slim AS dashboard
WORKDIR /dashboard
COPY dashboard/package.json dashboard/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY dashboard/ ./
RUN npm run build

FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install ".[api,standard]" && rm -rf /app/src
COPY --from=dashboard /dashboard/dist /app/dashboard
RUN useradd --create-home --uid 10001 datasentinel && mkdir /data && chown datasentinel /data
USER 10001
ENV DS_DATA_DIR=/data
WORKDIR /data
EXPOSE 8000
ENTRYPOINT ["datasentinel"]
CMD ["serve", "--host", "0.0.0.0", "--port", "8000", "--dashboard", "/app/dashboard"]
