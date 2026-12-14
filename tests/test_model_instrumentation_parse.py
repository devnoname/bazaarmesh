import logging

import httpx
import pytest

from agents.model import ModelClient, model_concurrency
from bazaar_mesh.errors import AppError


@pytest.mark.asyncio
@pytest.mark.parametrize("response, outcome, error", [
    (httpx.Response(200, text="not json"), "parse_error", AppError),
    (httpx.Response(200, json=[]), "parse_error", AttributeError),
    (httpx.Response(503, text="unavailable"), "http_error", AppError),
    (httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]}), "success", None),
])
async def test_outcome_includes_parsing(monkeypatch, caplog, response, outcome, error):
    class FakeClient:
        def __init__(self, **kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def post(self, url, **kwargs): return response

    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    caplog.set_level(logging.INFO, logger="agents.model")
    client = ModelClient(model="m", base_url="http://localhost/v1")
    if error:
        with pytest.raises(error):
            await client.chat([])
    else:
        assert (await client.chat([])).content == "ok"
    record = caplog.records[-1]
    assert record.model_outcome == outcome
    assert record.model_status == response.status_code
    assert model_concurrency() == {}
