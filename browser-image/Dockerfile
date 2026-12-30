FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive

# Empty installs current stable. A pin 404s once Google drops that build.
ARG CHROME_VERSION=159.0.8154.112
ARG GOOGLE_KEY_FPR=EB4C1BFD4F042F6DDDCCEC917721F63BD38B4796

RUN apt-get update && apt-get install -y --no-install-recommends \
    gnupg2 ca-certificates curl tini util-linux \
    tigervnc-standalone-server tigervnc-common xdotool openbox \
    fonts-liberation fonts-noto-cjk fonts-dejavu-core \
    fonts-noto-core fonts-noto-color-emoji fonts-cantarell fonts-urw-base35 fonts-freefont-ttf \
    libasound2 libatk-bridge2.0-0 libatk1.0-0 libatspi2.0-0 \
    libcups2 libdbus-1-3 libdrm2 libgbm1 libgtk-3-0 libnss3 libnss3-tools \
    libegl1 libegl-mesa0 \
    libxcomposite1 libxdamage1 libxfixes3 libxkbcommon0 libxrandr2 \
    x11-utils x11-xserver-utils xauth \
  && curl -fsSL -o /tmp/google.pub https://dl.google.com/linux/linux_signing_key.pub \
  && fpr="$(gpg --show-keys --with-colons /tmp/google.pub | awk -F: '/^fpr/{print $10; exit}')" \
  && if [ "$fpr" != "$GOOGLE_KEY_FPR" ]; then echo "Google signing key fingerprint $fpr != $GOOGLE_KEY_FPR" >&2; exit 1; fi \
  && gpg --dearmor -o /usr/share/keyrings/google.gpg /tmp/google.pub \
  && rm /tmp/google.pub \
  && echo "deb [arch=amd64 signed-by=/usr/share/keyrings/google.gpg] http://dl.google.com/linux/chrome/deb/ stable main" \
     > /etc/apt/sources.list.d/google-chrome.list \
  && apt-get update \
  && apt-get install -y --no-install-recommends \
     "google-chrome-stable${CHROME_VERSION:+=${CHROME_VERSION}-1}" \
  && apt-get purge -y --auto-remove gnupg2 \
  && ldconfig \
  && chmod 4755 /opt/google/chrome/chrome-sandbox \
  && useradd --create-home --uid 1000 --shell /bin/bash chrome \
  && chown -R chrome:chrome /home/chrome \
  && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir websockify==0.13.0 mitmproxy==11.0.2

# Chrome rejects user:pass in --proxy-server.
ARG GOST_VERSION=3.2.6
ARG GOST_SHA256=b39037b0380ea001fb3c0c28441c2e10bfc694f90682739a65b53e55dce5238b
RUN curl -fsSL -o /tmp/gost.tgz \
      "https://github.com/go-gost/gost/releases/download/v${GOST_VERSION}/gost_${GOST_VERSION}_linux_amd64.tar.gz" \
    && echo "${GOST_SHA256}  /tmp/gost.tgz" | sha256sum -c - \
    && tar -xzf /tmp/gost.tgz -C /usr/local/bin gost \
    && rm /tmp/gost.tgz \
    && chmod +x /usr/local/bin/gost

# v1.7.0
ARG NOVNC_COMMIT=63107bd06d9e1f6136ff21aeda8cd62cbf0d433e
RUN mkdir -p /app/novnc \
    && curl -fsSL "https://github.com/novnc/noVNC/archive/${NOVNC_COMMIT}.tar.gz" \
      | tar -xz --strip-components=1 -C /app/novnc

ENV DISPLAY_NUM=100
ENV DISPLAY=:100
ENV CHROME_CDP_PORT=9222
ENV VNC_WEB_PORT=6080
ENV CHROME_USER_DATA_DIR=/tmp/chrome-data

COPY start.sh /app/start.sh
COPY flows.py /app/flows.py
COPY openbox-rc.xml /app/openbox-rc.xml

# Still applied if a launch flag is dropped on restart.
COPY policies/managed/ /etc/opt/chrome/policies/managed/

WORKDIR /app

RUN chmod +x /app/start.sh

# Host network: unreaped children keep the slot ports.
ENTRYPOINT ["/usr/bin/tini", "--", "/app/start.sh"]
