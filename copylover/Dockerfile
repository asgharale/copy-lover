FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates libgomp1 tzdata \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 copylover \
    && useradd --uid 10001 --gid 10001 --home-dir /app copylover

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt "gunicorn>=23,<27"

COPY --chown=10001:10001 . .
RUN install -d -o 10001 -g 10001 /app/media /app/staticfiles /app/state \
    && install -d -m 0700 -o 10001 -g 10001 /app/reader

USER 10001:10001
