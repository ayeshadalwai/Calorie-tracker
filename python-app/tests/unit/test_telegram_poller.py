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


@pytest.mark.asyncio
async def test_relay_points_webhook_at_relay_stores_then_acknowledges(monkeypatch):
    stop = asyncio.Event()
    stored: list[int] = []
    calls: list[tuple[str, str, dict | None]] = []

    async def fake_handle(raw):
        stored.append(raw["update_id"])

    monkeypatch.setattr(poller, "handle_update", fake_handle)

    def respond(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        calls.append((request.method, str(request.url), body))
        if "api.telegram.org" in request.url.host:
            return httpx.Response(200, json={"ok": True, "result": True})
        assert request.headers["Authorization"] == "Bearer pw"
        if request.url.path == "/updates":
            return httpx.Response(200, json={"ok": True, "result": [{"update_id": 5}, {"update_id": 6}]})
        if request.url.path == "/ack":
            stop.set()
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(404)

    client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    settings = Settings(
        TELEGRAM_BOT_TOKEN="t", RELAY_URL="https://relay.example.workers.dev/", RELAY_PASSWORD="pw",
        TELEGRAM_WEBHOOK_SECRET="s3cret",
    )
    await asyncio.wait_for(poller.run_relay(settings, stop, http=client), timeout=5)

    _, url, body = calls[0]
    assert url.endswith("/setWebhook")
    assert body == {"url": "https://relay.example.workers.dev/telegram", "secret_token": "s3cret", "allowed_updates": ["message"]}
    assert stored == [5, 6]
    assert calls[-1][2] == {"up_to": 6}


@pytest.mark.asyncio
async def test_relay_does_not_acknowledge_what_it_could_not_store(monkeypatch):
    stop = asyncio.Event()
    acks: list[dict] = []

    async def flaky_handle(raw):
        if raw["update_id"] == 8:
            stop.set()
            raise RuntimeError("database down")

    monkeypatch.setattr(poller, "handle_update", flaky_handle)

    def respond(request: httpx.Request) -> httpx.Response:
        if "api.telegram.org" in request.url.host:
            return httpx.Response(200, json={"ok": True, "result": True})
        if request.url.path == "/updates":
            return httpx.Response(200, json={"ok": True, "result": [{"update_id": 7}, {"update_id": 8}, {"update_id": 9}]})
        acks.append(json.loads(request.content))
        return httpx.Response(200, json={"ok": True})

    client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    settings = Settings(TELEGRAM_BOT_TOKEN="t", RELAY_URL="https://r.example", RELAY_PASSWORD="pw", TELEGRAM_WEBHOOK_SECRET="s")
    await asyncio.wait_for(poller.run_relay(settings, stop, http=client), timeout=5)
    assert acks == [{"up_to": 7}]


@pytest.mark.asyncio
async def test_relay_refuses_to_start_without_https_or_password():
    await poller.run_relay(Settings(TELEGRAM_BOT_TOKEN="t", RELAY_URL="http://r.example", RELAY_PASSWORD="pw", TELEGRAM_WEBHOOK_SECRET="s"), asyncio.Event())
    await poller.run_relay(Settings(TELEGRAM_BOT_TOKEN="t", RELAY_URL="https://r.example", RELAY_PASSWORD="", TELEGRAM_WEBHOOK_SECRET="s"), asyncio.Event())
