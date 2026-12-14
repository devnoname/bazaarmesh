import asyncio
import logging

import httpx
import pytest

from agents.model import (ModelClient, ModelConfigurationError, model_attribution,
                          model_concurrency, normalize_endpoint)


def test_endpoint_validation_and_loopback_credentials(monkeypatch):
    monkeypatch.delenv("NO_SUCH_MODEL_KEY", raising=False)
    assert normalize_endpoint("https://EXAMPLE.com:443/v1/") == "https://example.com/v1/chat/completions"
    for url in ("http://user:secret@host/v1", "http://host/v1?key=secret", "ftp://host", "http://host/#secret"):
        with pytest.raises(ModelConfigurationError):
            normalize_endpoint(url)
    client = ModelClient(model="m", base_url="http://localhost.evil/v1", api_key_env="NO_SUCH_MODEL_KEY")
    with pytest.raises(ModelConfigurationError):
        client._headers()
    assert "Authorization" not in ModelClient(model="m", base_url="http://localhost:123/v1", api_key_env="NO_SUCH_MODEL_KEY")._headers()


@pytest.mark.asyncio
async def test_concurrency_attribution_and_cancellation(monkeypatch, caplog):
    entered = asyncio.Event()
    release = asyncio.Event()
    class FakeClient:
        def __init__(self, **kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def post(self, url, **kwargs):
            entered.set()
            await release.wait()
            return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})
    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    client = ModelClient(model="m", base_url="http://localhost/v1")
    caplog.set_level(logging.INFO, logger="agents.model")
    async def call():
        with model_attribution(task_id="room", purpose="agent"):
            return await client.chat([{"role": "user", "content": "private prompt"}])
    task = asyncio.create_task(call())
    await entered.wait()
    assert list(model_concurrency().values()) == [1]
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert model_concurrency() == {}
    assert caplog.records[-1].model_attribution == {"task_id": "room", "purpose": "agent"}
    assert "private prompt" not in caplog.text
    release.set()
    assert (await client.chat([])).content == "ok"
    assert caplog.records[-1].model_attribution == {}
    assert model_concurrency() == {}
