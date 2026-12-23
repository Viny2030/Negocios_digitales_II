from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.models.schemas import ChannelSearchRequest
from app.services.collectors.youtube import YouTubeCollector


def _response(payload: dict):
    return SimpleNamespace(status_code=200, text="", json=lambda: payload)


def _item(channel_id: str) -> dict:
    return {"snippet": {"channelId": channel_id}}


@pytest.mark.asyncio
async def test_search_channel_ids_paginates_deduplicates_and_respects_limit():
    pages = [
        _response({"items": [_item("c1"), _item("c1"), _item("c2")], "nextPageToken": "p2"}),
        _response({"items": [_item("c2"), _item("c3"), _item("c4")]}),
    ]
    calls: list[dict] = []

    class DummyClient:
        async def get(self, url: str, params: dict):
            calls.append(params)
            return pages[len(calls) - 1]

    channel_ids = await YouTubeCollector()._search_channel_ids(DummyClient(), query="music", limit=3)  # type: ignore[arg-type]

    assert channel_ids == ["c1", "c2", "c3"]
    assert len(calls) == 2
    assert calls[0]["maxResults"] == 50
    assert calls[0].get("pageToken") is None
    assert calls[1]["pageToken"] == "p2"


@pytest.mark.asyncio
async def test_search_channel_ids_single_page_supports_more_than_fifty():
    items = [_item(f"c{i}") for i in range(80)]
    calls: list[dict] = []

    class DummyClient:
        async def get(self, url: str, params: dict):
            calls.append(params)
            return _response({"items": items})

    channel_ids = await YouTubeCollector()._search_channel_ids(DummyClient(), query="music", limit=80)  # type: ignore[arg-type]

    assert len(channel_ids) == 80
    assert len(set(channel_ids)) == 80
    assert len(calls) == 1


def test_channel_search_limit_allows_802_and_2000_but_not_above_max():
    assert ChannelSearchRequest(query="music", limit=802).limit == 802
    assert ChannelSearchRequest(query="music", limit=2000).limit == 2000
    with pytest.raises(ValueError):
        ChannelSearchRequest(query="music", limit=2001)


@pytest.mark.asyncio
async def test_search_channel_ids_stops_on_repeated_page_token():
    calls = 0

    class DummyClient:
        async def get(self, url: str, params: dict):
            nonlocal calls
            calls += 1
            return _response({"items": [_item("c1")], "nextPageToken": "again"})

    channel_ids = await YouTubeCollector()._search_channel_ids(DummyClient(), query="music", limit=100)  # type: ignore[arg-type]

    assert channel_ids == ["c1"]
    assert calls == 2
