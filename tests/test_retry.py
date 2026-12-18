"""Offline tests for the relevance-scored retry loop in search_shopping.

fetch_search_html is monkeypatched with synthetic junk/correct/blocked pages
so the retry semantics are verified without network access.
"""

import asyncio

import pytest

from shopping_search_mcp import shopping as shopping_mod
from shopping_search_mcp.shopping import BlockedError, search_shopping

_GOOD_CARDS = "".join(
    f'<div data-cid="{i}" data-pid="p{i}">'
    f'<div role="img" title="NVIDIA DGX Spark {i}"></div>'
    f'<div aria-label="Current Price: $8,9{i}.69. "></div>'
    f'<div jsname="ZvZkAe" aria-label="NVIDIA DGX Spark {i}.  Current Price: '
    f'$8,9{i}.69. Serversimply.com & more. Rated 5.0 out of 5. 28 reviews. '
    f'Go to product viewer for this item."></div>'
    f'<div aria-label="Rated 5.0 out of 5. 28 reviews. "></div>'
    f"</div>"
    for i in range(3)
)
_GOOD_PAGE = f"<html><head><title>dgx spark - Google Shopping</title></head><body>{_GOOD_CARDS}</body></html>"

_JUNK_CARDS = "".join(
    f'<div data-cid="j{i}">'
    f'<div role="img" title="EVGA GeForce GTX {900 + i} Graphics Card"></div>'
    f'<div aria-label="Current Price: ${100 + i}.99. "></div>'
    f'<div jsname="ZvZkAe" aria-label="EVGA GeForce GTX {900 + i} Graphics Card.  '
    f'Current Price: ${100 + i}.99. SomeStore. Rated 4.0 out of 5. 5 reviews. '
    f'Go to product viewer for this item."></div>'
    f"</div>"
    for i in range(3)
)
_JUNK_PAGE = f"<html><head><title>q - Google Shopping</title></head><body>{_JUNK_CARDS}</body></html>"


def test_first_attempt_good_returns_immediately(monkeypatch):
    calls = {"n": 0}

    async def fake_fetch(query, **kw):
        calls["n"] += 1
        return _GOOD_PAGE, "https://www.google.com/search?q=good"

    monkeypatch.setattr(shopping_mod, "fetch_search_html", fake_fetch)
    result = asyncio.run(search_shopping("dgx spark", retry_delay=0))
    assert calls["n"] == 1
    assert result.product_count == 3
    assert result.note is None
    assert result.resolved_url == "https://www.google.com/search?q=good"


def test_junk_then_good_retries_and_returns_good(monkeypatch):
    calls = {"n": 0}

    async def fake_fetch(query, **kw):
        calls["n"] += 1
        if calls["n"] == 1:
            return _JUNK_PAGE, "https://www.google.com/search?q=junk"
        return _GOOD_PAGE, "https://www.google.com/search?q=good"

    monkeypatch.setattr(shopping_mod, "fetch_search_html", fake_fetch)
    result = asyncio.run(search_shopping("dgx spark", retry_delay=0))
    assert calls["n"] == 2
    assert result.product_count == 3
    assert all("spark" in p.title.lower() for p in result.products)
    assert result.note is None


def test_all_junk_returns_best_with_warning(monkeypatch):
    async def fake_fetch(query, **kw):
        return _JUNK_PAGE, "https://www.google.com/search?q=junk"

    monkeypatch.setattr(shopping_mod, "fetch_search_html", fake_fetch)
    result = asyncio.run(search_shopping("dgx spark", max_attempts=2, retry_delay=0))
    assert result.product_count == 3
    assert result.note is not None
    assert "do not match" in result.note


def test_blocked_then_good_recovers(monkeypatch):
    calls = {"n": 0}

    async def fake_fetch(query, **kw):
        calls["n"] += 1
        if calls["n"] == 1:
            raise BlockedError("bot check")
        return _GOOD_PAGE, "u"

    monkeypatch.setattr(shopping_mod, "fetch_search_html", fake_fetch)
    result = asyncio.run(search_shopping("dgx spark", retry_delay=0))
    assert calls["n"] == 2
    assert result.product_count == 3


def test_all_blocked_raises(monkeypatch):
    async def fake_fetch(query, **kw):
        raise BlockedError("bot check")

    monkeypatch.setattr(shopping_mod, "fetch_search_html", fake_fetch)
    with pytest.raises(BlockedError):
        asyncio.run(search_shopping("dgx spark", max_attempts=2, retry_delay=0))


def test_relevance_score_basics():
    good = shopping_mod.parse_search_page(_GOOD_PAGE, query="dgx spark")
    assert shopping_mod._relevance_score(good.products, "dgx spark") == 3
    junk = shopping_mod.parse_search_page(_JUNK_PAGE, query="dgx spark")
    assert shopping_mod._relevance_score(junk.products, "dgx spark") == 0