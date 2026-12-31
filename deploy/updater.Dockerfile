FROM alpine:3.22@sha256:49340b346798875b5592e5d420241f2f9cfba5f47e62ebb1446a1b34734e898f AS updater
RUN apk add --no-cache python3 py3-cryptography git docker-cli docker-cli-compose
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp
WORKDIR /app
COPY pyproject.toml LICENSE ./
COPY release/launcher.py release/updater.py release/release.pub ./release/
CMD ["python3", "-m", "release.updater"]
