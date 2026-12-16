from __future__ import annotations
import json
import pytest
from app.llm import pi_runner


def test_protocol_frames_are_versioned_and_bounded():
    frame = json.loads(pi_runner._frame("run", "abc", {"prompt": "hello"}))
    assert frame == {"v": 1, "type": "run", "id": "abc", "payload": {"prompt": "hello"}}
    with pytest.raises(Exception, match="过大"):
        pi_runner._frame("run", "abc", {"prompt": "x" * pi_runner.MAX_FRAME_BYTES})


def test_cache_warming_requires_explicit_ttl_and_complete_price(monkeypatch):
    monkeypatch.setattr(pi_runner.config, "get_setting", lambda key, default="": "")
    rate = {"input_price_per_million": "1", "output_price_per_million": "2", "cache_read_price_per_million": "0.1"}
    cache, cost = pi_runner._safe_model_cache("m", rate)
    assert cache is None
    assert cost["cacheRead"] == pytest.approx(0.0000001)

    monkeypatch.setattr(pi_runner.config, "get_setting", lambda key, default="": "600" if "ttl" in key else "0.2")
    cache, cost = pi_runner._safe_model_cache("m", rate)
    assert cache == {"short": 600}
    assert cost["cacheWrite"] == pytest.approx(0.0000002)
