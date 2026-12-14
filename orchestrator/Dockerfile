FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    DEBIAN_FRONTEND=noninteractive

# Dev only: xdotool against an external X server.
RUN apt-get update && apt-get install -y --no-install-recommends \
    xdotool \
    ca-certificates \
  && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY pyproject.toml requirements.lock /app/
RUN pip install --no-cache-dir --require-hashes -r /app/requirements.lock

COPY src /app/src
RUN pip install --no-cache-dir hatchling==1.27.0 \
 && pip install --no-cache-dir --no-deps --no-build-isolation .

EXPOSE 9100

ENV PAIRTAB_HOST=127.0.0.1 \
    PAIRTAB_PORT=9100

CMD ["pairtab-api"]
