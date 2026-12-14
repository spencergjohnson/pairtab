from __future__ import annotations

from typing import Any

from pairtab_api.proxy_url import proxy_needs_gost, redact_proxy_url


def build_connection_path(
    *,
    proxy: str | None = None,
    local_proxy_port: int | None = None,
    mitm_port: int | None = None,
) -> dict[str, Any]:
    hops = [
        {"role": "browser", "label": "Browser"},
        {
            "role": "mitm",
            "label": f"mitm :{mitm_port}" if mitm_port else "mitm",
            "detail": "records every request",
        },
    ]
    if proxy and local_proxy_port and proxy_needs_gost(proxy):
        hops.append(
            {
                "role": "gost",
                "label": f"gost :{local_proxy_port}",
                "detail": "proxy auth / SOCKS DNS",
            }
        )
    if proxy:
        hops.append({"role": "proxy", "label": redact_proxy_url(proxy) or "proxy"})
    hops.append({"role": "origin", "label": "origin"})
    return {
        "hops": hops,
        "summary": " → ".join(h["label"] for h in hops),
        "proxy": redact_proxy_url(proxy),
        "local_proxy_port": local_proxy_port or None,
    }


def connection_path_for_slot(slot: Any) -> dict[str, Any]:
    return build_connection_path(
        proxy=getattr(slot, "proxy", None),
        local_proxy_port=getattr(slot, "local_proxy_port", None),
        mitm_port=getattr(slot, "mitm_port", None),
    )
