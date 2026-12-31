FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATA_DIR=/data
WORKDIR /app
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin volrix \
 && install -d -o volrix -g volrix -m 0700 /data /ticks /spool
COPY requirements.lock ./
RUN --mount=from=ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f,source=/uv,target=/usr/local/bin/uv \
    --mount=type=cache,target=/root/.cache/uv \
    UV_LINK_MODE=copy uv pip install --system --require-hashes --compile-bytecode -r requirements.lock
COPY pyproject.toml LICENSE ./
COPY core ./core
COPY brokers ./brokers
COPY backend ./backend
COPY scheduler ./scheduler
COPY engine ./engine
COPY market_data ./market_data
COPY legs ./legs
COPY strategy ./strategy
RUN install -d -o volrix -g volrix -m 0700 /run/volrix /run/volrix/encryption /run/volrix/service /run/volrix/bus \
      /run/volrix/users /run/volrix/users/backend /run/volrix/users/engine /run/volrix/users/legs \
      /run/volrix/users/scheduler /run/volrix/users/stream /run/volrix/users/history /run/volrix/users/strategy \
 && install -d -o volrix -g volrix -m 0750 /run/volrix/nats-auth /run/volrix/redis-auth
USER volrix
EXPOSE 8000
CMD ["sh", "-c", "alembic -c backend/alembic.ini upgrade head && exec uvicorn backend.main:app --host 0.0.0.0 --port 8000 --no-server-header --timeout-graceful-shutdown 5 --timeout-keep-alive 75"]

FROM runtime AS greeks
USER root
COPY requirements-greeks.lock ./
RUN --mount=from=ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f,source=/uv,target=/usr/local/bin/uv \
    --mount=type=cache,target=/root/.cache/uv \
    UV_LINK_MODE=copy uv pip install --system --require-hashes --compile-bytecode -r requirements-greeks.lock
ENV NUMBA_CACHE_DIR=/tmp/numba
USER volrix
CMD ["python", "-m", "market_data.stream"]

FROM greeks AS strategy
USER root
COPY requirements-strategy.lock ./
RUN --mount=from=ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f,source=/uv,target=/usr/local/bin/uv \
    --mount=type=cache,target=/root/.cache/uv \
    UV_LINK_MODE=copy uv pip install --system --require-hashes --compile-bytecode -r requirements-strategy.lock
USER volrix
CMD ["python", "-m", "strategy"]

FROM strategy AS checks
USER root
COPY requirements-dev.lock ./
RUN --mount=from=ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f,source=/uv,target=/usr/local/bin/uv \
    --mount=type=cache,target=/root/.cache/uv \
    UV_LINK_MODE=copy uv pip install --system --require-hashes --compile-bytecode -r requirements-dev.lock
COPY tests ./tests
COPY scripts/install.sh scripts/init-env.sh ./scripts/
COPY release/launcher.py release/notes.py release/package.py release/updater.py ./release/
COPY compose.yaml example.env ./
COPY deploy/nats.conf deploy/Caddyfile ./deploy/
USER volrix
CMD ["ruff", "check", "."]
