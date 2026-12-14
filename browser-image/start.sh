#!/bin/bash
set -euo pipefail

DISPLAY_NUM="${DISPLAY_NUM:-100}"
DISPLAY=":${DISPLAY_NUM}"
CHROME_CDP_PORT="${CHROME_CDP_PORT:-9222}"
VNC_WEB_PORT="${VNC_WEB_PORT:-6080}"
CHROME_USER_DATA_DIR="${CHROME_USER_DATA_DIR:-/tmp/chrome-data}"
CHROME_PROXY="${CHROME_PROXY:-}"
LOCAL_PROXY_PORT="${LOCAL_PROXY_PORT:-}"
MITM_PORT="${MITM_PORT:-8080}"
MAX_RESTARTS=5

# X screen is the spoofed screen.
SCREEN_W="${CHROME_WINDOW_WIDTH:-1920}"
SCREEN_H="${CHROME_WINDOW_HEIGHT:-1080}"
case "$SCREEN_W" in ''|*[!0-9]*) SCREEN_W=1920 ;; esac
case "$SCREEN_H" in ''|*[!0-9]*) SCREEN_H=1080 ;; esac
if [ "$SCREEN_W" -gt 1920 ]; then SCREEN_W=1920; fi
if [ "$SCREEN_H" -gt 1080 ]; then SCREEN_H=1080; fi
if [ "$SCREEN_W" -lt 800 ]; then SCREEN_W=1920; fi
if [ "$SCREEN_H" -lt 600 ]; then SCREEN_H=1080; fi
AVAIL_INSET="${CHROME_SCREEN_AVAIL_INSET:-0}"
case "$AVAIL_INSET" in ''|*[!0-9]*) AVAIL_INSET=0 ;; esac
if [ "$AVAIL_INSET" -gt 120 ]; then AVAIL_INSET=0; fi
AVAIL_EDGE="${CHROME_SCREEN_AVAIL_EDGE:-bottom}"
[ "$AVAIL_EDGE" = "top" ] || AVAIL_EDGE=bottom
RESTART_COUNT=0

CONTAINER_ID=$(hostname | cut -c1-12)

export DISPLAY
if [ -n "${TZ:-}" ]; then
    export TZ
fi

XVFB_PID=""
WM_PID=""
VNC_PROXY_PID=""
MONITOR_PID=""
GOST_PID=""
MITM_PID=""

cleanup() {
    local pids=()
    [ -n "$MONITOR_PID" ] && pids+=("$MONITOR_PID")
    [ -n "$VNC_PROXY_PID" ] && pids+=("$VNC_PROXY_PID")
    [ -n "$WM_PID" ] && pids+=("$WM_PID")
    [ -n "$XVFB_PID" ] && pids+=("$XVFB_PID")
    [ -n "$GOST_PID" ] && pids+=("$GOST_PID")
    [ -n "$MITM_PID" ] && pids+=("$MITM_PID")
    if [ -f /tmp/chrome.pid ]; then
        local cpid
        cpid=$(cat /tmp/chrome.pid 2>/dev/null || true)
        [ -n "$cpid" ] && pids+=("$cpid")
    fi
    if [ "${#pids[@]}" -gt 0 ]; then
        kill "${pids[@]}" 2>/dev/null || true
    fi
}
trap cleanup TERM INT EXIT

proxy_has_auth() {
    case "${CHROME_PROXY}" in
        *://*@*) return 0 ;;
        *) return 1 ;;
    esac
}

# SOCKS DNS goes through gost; Chrome would resolve locally.
proxy_needs_gost() {
    if proxy_has_auth; then
        return 0
    fi
    case "${CHROME_PROXY}" in
        socks5://*|socks5h://*) return 0 ;;
        *) return 1 ;;
    esac
}

ensure_gost() {
    if [ -n "$GOST_PID" ] && kill -0 "$GOST_PID" 2>/dev/null; then
        return 0
    fi
    if [ -z "$LOCAL_PROXY_PORT" ]; then
        echo "[Proxy] ERROR: gost hop required but LOCAL_PROXY_PORT unset" >&2
        return 1
    fi
    local upstream="${CHROME_PROXY}"
    # socks5h:// is a curl-ism.
    case "${upstream}" in
        socks5h://*) upstream="socks5://${upstream#socks5h://}" ;;
    esac
    # Extended SOCKS auth methods EOF some servers.
    case "${upstream}" in
        socks5://*)
            case "${upstream}" in
                *\?*) upstream="${upstream}&notls=true" ;;
                *)    upstream="${upstream}?notls=true" ;;
            esac
            ;;
    esac
    # ${var%%@*} would keep user:pass.
    local redacted="${upstream}"
    case "${redacted}" in
        *://*@*) redacted="${redacted%%://*}://${redacted#*@}" ;;
    esac
    echo "[Proxy] Starting gost on 127.0.0.1:$LOCAL_PROXY_PORT -> ${redacted} (DNS via upstream when SOCKS)"
    gost -L "http://127.0.0.1:${LOCAL_PROXY_PORT}" -F "${upstream}" &
    GOST_PID=$!
    sleep 0.3
    if ! kill -0 "$GOST_PID" 2>/dev/null; then
        echo "[Proxy] ERROR: gost failed to start" >&2
        GOST_PID=""
        return 1
    fi
    return 0
}

# Chromium last-wins if --disable-features is repeated.
# Disabling WebRtcHideLocalIpsWithMdns exposes local IPs.
CHROME_DISABLE_FEATURES="TranslateUI,WebRtcAllowNonSecureConnections"

print_banner() {
    local banner="═══════════════════════════════════════════════════"
    local proxy_line="(none, direct)"
    if [ -n "$CHROME_PROXY" ]; then
        if proxy_needs_gost; then
            proxy_line="gost :$LOCAL_PROXY_PORT -> upstream"
        else
            proxy_line="upstream proxy"
        fi
    fi
    echo "$banner"
    echo "  pairtab container (pure runtime, host=$CONTAINER_ID)"
    echo "  Display:       $DISPLAY"
    echo "  Chrome CDP:    127.0.0.1:$CHROME_CDP_PORT  (loopback only)"
    echo "  noVNC:         127.0.0.1:$VNC_WEB_PORT"
    echo "  User-data-dir: $CHROME_USER_DATA_DIR"
    echo "  mitmdump:      127.0.0.1:$MITM_PORT -> $proxy_line"
    echo "  disable_features: $CHROME_DISABLE_FEATURES"
    echo "$banner"
}

mkdir -p "$CHROME_USER_DATA_DIR"
# Profile mounts are often root-owned.
chown -R chrome:chrome "$CHROME_USER_DATA_DIR" 2>/dev/null || true
# setDownloadBehavior requires this path.
mkdir -p /home/chrome/Downloads
chown chrome:chrome /home/chrome/Downloads 2>/dev/null || true

# Chrome trusts NSS, not the system CA store.
trust_mitm_ca() {
    local cert="/pairtab-ca/mitmproxy-ca-cert.pem"
    if [ ! -f "$cert" ]; then
        echo "[MITM] ERROR: CA not mounted at $cert" >&2
        return 1
    fi
    runuser -u chrome -- mkdir -p /home/chrome/.pki/nssdb
    runuser -u chrome -- certutil -d sql:/home/chrome/.pki/nssdb -N --empty-password 2>/dev/null || true
    runuser -u chrome -- certutil -d sql:/home/chrome/.pki/nssdb -D -n "Pairtab MITM CA" 2>/dev/null || true
    runuser -u chrome -- certutil -d sql:/home/chrome/.pki/nssdb \
        -A -n "Pairtab MITM CA" -t "C,," -i "$cert"
    echo "[MITM] CA trusted in NSS db"
}

start_mitm() {
    local mode="regular"
    if [ -n "$CHROME_PROXY" ]; then
        if proxy_needs_gost; then
            ensure_gost || return 1
            mode="upstream:http://127.0.0.1:${LOCAL_PROXY_PORT}"
        else
            mode="upstream:${CHROME_PROXY}"
        fi
    fi
    # CA key stays root-only.
    mkdir -p /pairtab
    install -d -m 0700 /tmp/mitm
    install -m 0600 /pairtab-ca/mitmproxy-ca.pem /tmp/mitm/mitmproxy-ca.pem
    mitmdump -q --mode "$mode" --listen-host 127.0.0.1 --listen-port "$MITM_PORT" \
        --set confdir=/tmp/mitm -s /app/flows.py &
    MITM_PID=$!
    sleep 1
    if ! kill -0 "$MITM_PID" 2>/dev/null; then
        echo "[MITM] ERROR: mitmdump failed to start" >&2
        return 1
    fi
    echo "[MITM] mitmdump on 127.0.0.1:$MITM_PORT (PID $MITM_PID)"
}

trust_mitm_ca
start_mitm
print_banner

launch_chrome() {
    local attempt=$((RESTART_COUNT + 1))
    echo "[Chrome] Launching on $DISPLAY as user chrome (attempt $attempt) ..."

    rm -rf "$CHROME_USER_DATA_DIR/Singleton"* 2>/dev/null || true
    chown -R chrome:chrome "$CHROME_USER_DATA_DIR" 2>/dev/null || true

    pkill -f "chrome.*$DISPLAY_NUM" 2>/dev/null || true
    sleep 1

    # Loopback bypasses the proxy. WebRTC UDP is blocked.
    local proxy_args=(
        --proxy-server="http://127.0.0.1:${MITM_PORT}"
        --force-webrtc-ip-handling-policy=disable_non_proxied_udp
    )
    echo "[Chrome] proxy_args: ${proxy_args[*]}"
    echo "[Chrome] disable_features: $CHROME_DISABLE_FEATURES"

    local lang_args=()
    if [ -n "${CHROME_LANG:-}" ]; then
        lang_args+=(--lang="${CHROME_LANG}")
        echo "[Chrome] lang: ${CHROME_LANG} tz: ${TZ:-}"
    fi

    # UA version comes from the installed binary.
    CHROME_FULL_VER="$(google-chrome-stable --version 2>/dev/null | grep -oE '[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+' | head -1 || true)"
    if [ -z "${CHROME_FULL_VER}" ]; then
        CHROME_FULL_VER="145.0.0.0"
    fi
    CHROME_UA="Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/${CHROME_FULL_VER} Safari/537.36"
    echo "[Chrome] user-agent version: ${CHROME_FULL_VER}"

    WIN_W="$SCREEN_W"
    WIN_H=$(( SCREEN_H - AVAIL_INSET ))
    echo "[Chrome] window-size: ${WIN_W}x${WIN_H}"

    # Zygote needs seccomp=unconfined in pool.py. Chrome 151+ rejects --no-zygote without --no-sandbox.
    runuser -u chrome -- env \
        DISPLAY="$DISPLAY" \
        HOME=/home/chrome \
        XAUTHORITY="${XAUTHORITY:-}" \
        TZ="${TZ:-}" \
        google-chrome-stable \
        --ignore-gpu-blocklist \
        --use-angle=gl \
        --disable-blink-features=AutomationControlled \
        --blink-settings=primaryPointerType=4,availablePointerTypes=4,primaryHoverType=2,availableHoverTypes=2 \
        --disable-extensions \
        --no-first-run \
        --disable-default-apps \
        --disable-sync \
        --disable-translate \
        --metrics-recording-only \
        --disable-component-update \
        --disable-renderer-backgrounding \
        --disable-hang-monitor \
        --disk-cache-size=1 \
        --log-level=0 \
        --window-size="${WIN_W},${WIN_H}" \
        --user-agent="${CHROME_UA}" \
        --remote-debugging-address=127.0.0.1 \
        --remote-debugging-port="$CHROME_CDP_PORT" \
        --user-data-dir="$CHROME_USER_DATA_DIR" \
        --disable-ipc-flooding-protection \
        --disable-backgrounding-occluded-windows \
        --disable-features="$CHROME_DISABLE_FEATURES" \
        --disable-session-crashed-bubble \
        "${lang_args[@]}" \
        "${proxy_args[@]}" \
        about:blank \
        &

    local chrome_pid=$!

    for i in $(seq 1 60); do
        if curl -sf "http://127.0.0.1:$CHROME_CDP_PORT/json/version" >/dev/null 2>&1; then
            echo "[Chrome] Ready on CDP port $CHROME_CDP_PORT (PID $chrome_pid)"
            echo "$chrome_pid" > /tmp/chrome.pid
            return 0
        fi
        if [ "$i" -eq 60 ]; then
            echo "[Chrome] ERROR: Failed to start within 60s" >&2
            return 1
        fi
        sleep 1
    done
}

echo "[VNC] Starting Xvnc on $DISPLAY ..."
Xvnc "$DISPLAY" -geometry "${SCREEN_W}x${SCREEN_H}" -depth 24 -SecurityTypes None -localhost -noreset &
XVFB_PID=$!

for i in $(seq 1 30); do
    if [ -e "/tmp/.X11-unix/X${DISPLAY_NUM}" ]; then
        echo "[VNC] Ready on $DISPLAY (PID $XVFB_PID)"
        break
    fi
    if [ "$i" -eq 30 ]; then
        echo "[VNC] ERROR: failed to start" >&2
        exit 1
    fi
    sleep 0.5
done

xhost +SI:localuser:chrome 2>/dev/null || xhost +local: 2>/dev/null || true

echo "[WM] Starting openbox on $DISPLAY ..."
# Margins keep outerHeight equal to screen.availHeight.
OPENBOX_RC=/tmp/openbox-rc.xml
if [ "$AVAIL_EDGE" = "top" ]; then M_TOP=$AVAIL_INSET; M_BOTTOM=0; else M_TOP=0; M_BOTTOM=$AVAIL_INSET; fi
sed -e "s#<top>0</top>#<top>${M_TOP}</top>#" -e "s#<bottom>0</bottom>#<bottom>${M_BOTTOM}</bottom>#" \
    /app/openbox-rc.xml > "$OPENBOX_RC"
echo "[WM] screen ${SCREEN_W}x${SCREEN_H}, avail inset ${AVAIL_INSET}px (${AVAIL_EDGE})"
openbox --config-file "$OPENBOX_RC" --sm-disable &
WM_PID=$!
sleep 0.5
echo "[WM] openbox running (PID $WM_PID)"

# Without vncconfig, noVNC paste never reaches Chrome.
if command -v vncconfig >/dev/null 2>&1; then
    echo "[VNC] Starting vncconfig -nowin ..."
    vncconfig -nowin &
fi

echo "[VNC-Web] Starting noVNC on port $VNC_WEB_PORT ..."
# Loopback only; the orchestrator proxies it.
websockify \
    --web=/app/novnc \
    "127.0.0.1:${VNC_WEB_PORT}" \
    "127.0.0.1:$((5900 + DISPLAY_NUM))" \
    &
VNC_PROXY_PID=$!
echo "[VNC-Web] noVNC bridged to display $DISPLAY (PID $VNC_PROXY_PID)"

chrome_monitor() {
    while true; do
        if ! launch_chrome; then
            RESTART_COUNT=$((RESTART_COUNT + 1))
            if [ "$RESTART_COUNT" -gt "$MAX_RESTARTS" ]; then
                echo "[Chrome] Giving up after $MAX_RESTARTS failed starts" >&2
                exit 1
            fi
            sleep 3
            continue
        fi

        local chrome_pid
        chrome_pid=$(cat /tmp/chrome.pid 2>/dev/null || echo "")
        echo "[Monitor] Watching Chrome PID $chrome_pid ..."
        wait "$chrome_pid" || true
        local exit_code=$?

        if [ "$exit_code" -eq 0 ]; then
            echo "[Chrome] Exited cleanly"
            return 0
        fi

        RESTART_COUNT=$((RESTART_COUNT + 1))
        if [ "$RESTART_COUNT" -gt "$MAX_RESTARTS" ]; then
            echo "[Chrome] Crashed $MAX_RESTARTS times, giving up" >&2
            exit 1
        fi
        echo "[Chrome] Crashed (PID $chrome_pid, exit $exit_code), restarting in 3s ..."
        sleep 3
    done
}

chrome_monitor &
MONITOR_PID=$!
echo "[Monitor] Chrome crash monitor (PID $MONITOR_PID)"

# || true so set -e does not skip the trap.
wait "$MONITOR_PID" || true
