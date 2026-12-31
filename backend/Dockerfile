# syntax=docker/dockerfile:1
# One image for the api, the guard, the worker and the one-off commands. Only the command differs.
# Built for arm64 on AWS (cheaper), and for whatever your laptop is locally.

FROM python:3.13-slim-trixie AS build
COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/venv UV_PYTHON_DOWNLOADS=never
# For slow or shaky lines. uv tries again on the connection it has, and when that one is dead, every try fails. So uv is
# started again instead, with new connections. What has arrived is kept outside the image, also for the next version.
ENV UV_CONCURRENT_DOWNLOADS=4 UV_HTTP_RETRIES=1
WORKDIR /src
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    for try in 1 2 3 4 5 6 7 8; do \
      uv sync --locked --no-dev --no-install-project && exit 0; \
      echo "Try $try of 8 did not finish. What has arrived is kept."; sleep 3; \
    done; exit 1

FROM python:3.13-slim-trixie
RUN groupadd --gid 10001 app && useradd --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app \
    && install -d -o app -g app -m 700 /state # only the sign-in page of a small server keeps something here
# Amazon's certificates, so the connection to RDS can be fully verified.
ADD --chmod=0444 https://truststore.pki.rds.amazonaws.com/global/global-bundle.pem /etc/ssl/certs/rds.pem
COPY --from=build /venv /venv
WORKDIR /srv
COPY alembic.ini ./
COPY migrations ./migrations
COPY app ./app
ENV PATH=/venv/bin:$PATH PYTHONPATH=/srv PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
# Not root, and nothing here can be changed at run time: on AWS the disk is read-only except /tmp.
USER 10001:10001
EXPOSE 8000
# Five seconds at the end, because pages that listen for news stay connected for minutes.
CMD ["uvicorn", "app.api.app:main", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--no-server-header", "--timeout-graceful-shutdown", "5"]
