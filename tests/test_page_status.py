from __future__ import annotations

from pairtab.page_status import classify_page


def test_soft_404_title_on_200_is_not_missing() -> None:
    assert (
        classify_page(url="https://a.example/x", title="soft 404", http_status=200)[
            "page"
        ]
        == "ok"
    )
    # Without a known status the old title heuristic still applies.
    assert (
        classify_page(url="https://a.example/x", title="soft 404")["page"] == "missing"
    )


def test_real_404_title_is_missing() -> None:
    out = classify_page(
        url="https://a.example/x", title="404 Not Found", http_status=404
    )
    assert out["page"] == "missing"


def test_http_404_with_ordinary_title_is_missing() -> None:
    out = classify_page(
        url="https://a.example/gone", title="Gone fishing", http_status=404
    )
    assert out["page"] == "missing"


def test_empty_403_without_challenge_is_missing() -> None:
    out = classify_page(url="https://a.example/", title="a.example", http_status=403)
    assert out["page"] == "missing"


def test_challenge_403_stays_challenge() -> None:
    block = {"blocked": True, "kind": "cf_interstitial", "signal": "dom"}
    out = classify_page(
        url="https://a.example/", title="Just a moment...", block=block, http_status=403
    )
    assert out["page"] == "challenge"


def test_cloudflare_522_error_page_is_not_challenge() -> None:
    block = {"blocked": True, "kind": "cf_interstitial", "signal": "dom"}
    out = classify_page(
        url="https://a.example/",
        title="a.example | 522: Connection timed out",
        block=block,
        http_status=522,
    )
    assert out["page"] != "challenge"
