# Test Buddy web app in one container (docs/docker.md). Same packages as the Windows install: the hashed lockfile
# through requirements/install.py. SQLite and one process, so run one container only. Data lives in /data (a
# volume); nothing secret is built in: settings and secrets are environment variables given when it starts.
# Base images are pinned by digest; update them on purpose (docs/docker.md, "Updating the base images").

# 1. The web page (React + Vite): exact versions from package-lock.json.
FROM node:22-bookworm-slim@sha256:bb1bfa8eeb0ecbb463fc52f1b689d147b73f53cc57ab6cf0d22eb27504e27070 AS page
WORKDIR /src/web/frontend
COPY web/frontend/package.json web/frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/frontend/ ./
RUN npm run build

# 2. Python packages: every file's hash checked, wheels only (requirements/install.py web).
FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS python
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY requirements/ requirements/
COPY engine/ engine/
COPY web/backend/ web/backend/
RUN python -m venv /opt/venv && /opt/venv/bin/python requirements/install.py web --quiet

# 3. What runs: the same Python image, the packages and code from stage 2 (same paths, so the editable install
#    still points at them), the built page, and Playwright's Chromium with the system libraries it needs.
FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright
COPY --from=python /opt/venv /opt/venv
COPY --from=python /app /app
COPY --from=page /src/web/frontend/dist /app/web/frontend/dist
# libatomic1: Playwright's own Node.js needs it before it can install anything (the slim image lacks it)
RUN apt-get update \
    && apt-get install -y --no-install-recommends libatomic1 \
    && python -m playwright install --with-deps chromium \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 10001 --user-group --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin testbuddy \
    && mkdir /data && chown testbuddy:testbuddy /data
WORKDIR /app
USER testbuddy
# no home folder: caches (fonts, browsers' profiles) go to /tmp, which compose.yaml keeps in memory
ENV HOME=/tmp
VOLUME ["/data"]
EXPOSE 8765
# /api/auth/state needs no login and shows no secrets: it answers once the app is up.
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/api/auth/state', timeout=4)"]
# Inside the container it listens on every address of the container; compose.yaml publishes the port on this
# computer only. The first admin is made with --create-admin (docs/docker.md), never through the setup page.
CMD ["python", "-m", "testbuddy_web", "--host", "0.0.0.0", "--port", "8765", "--no-open", "--data-dir", "/data"]
