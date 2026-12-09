import asyncio
import json

import httpx
import pytest

from app.config import Settings
from app.telegram_bot import poller


@pytest.mark.asyncio
async def test_poller_deletes_webhook_feeds_updates_and_advances_offset(monkeypatch):
    stop = asyncio.Event()
    seen_updates: list[int] = []
    requests: list[tuple[str, dict]] = []

    async def fake_handle(raw):
        seen_updates.append(raw["update_id"])

    monkeypatch.setattr(poller, "handle_update", fake_handle)

    def respond(request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        params = json.loads(request.content or b"{}")
        requests.append((method, params))
        if method == "deleteWebhook":
            return httpx.Response(200, json={"ok": True, "result": True})
        if "offset" not in params:
            return httpx.Response(200, json={"ok": True, "result": [{"update_id": 10}, {"update_id": 11}]})
        stop.set()
        return httpx.Response(200, json={"ok": True, "result": []})

    client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    settings = Settings(TELEGRAM_BOT_TOKEN="t")
    await asyncio.wait_for(poller.run_forever(settings, stop, http=client), timeout=5)

    assert requests[0][0] == "deleteWebhook"
    assert seen_updates == [10, 11]
    assert requests[-1] == ("getUpdates", {"timeout": poller.LONG_POLL_SECONDS, "allowed_updates": ["message"], "offset": 12})


@pytest.mark.asyncio
async def test_poller_does_nothing_without_a_token():
    await poller.run_forever(Settings(TELEGRAM_BOT_TOKEN=""), asyncio.Event())
