"""Isolated per-test PostgreSQL schema fixture and synthetic image helpers."""
from __future__ import annotations

import io
import os
import random
from pathlib import Path
from typing import Iterator
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from PIL import Image, ImageDraw
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.db.session import reset_engine
from app.llm.client import reset_endpoint_cache


def _test_database_base_url() -> str:
    return os.getenv(
        "TEST_DATABASE_URL",
        "postgresql://workbench:workbench-v2-dev@127.0.0.1:15433/visual_knowledge_v2_test",
    )


def make_textured_png(width: int = 512, height: int = 384, *, seed: int = 1, compress_level: int = 6) -> bytes:
    """Create a deterministic high-edge-variance RGB PNG image passing quality checks."""
    rng = random.Random(seed)
    img = Image.new("RGB", (width, height), (242, 245, 248))
    draw = ImageDraw.Draw(img)
    for i in range(40):
        x0 = rng.randint(10, width - 80)
        y0 = rng.randint(10, height - 80)
        x1 = x0 + rng.randint(25, 70)
        y1 = y0 + rng.randint(25, 70)
        color = (rng.randint(20, 210), rng.randint(20, 210), rng.randint(20, 210))
        if i % 2 == 0:
            draw.rectangle([x0, y0, x1, y1], outline=color, fill=color)
        else:
            draw.line([x0, y0, x1, y1], fill=color, width=3)
    buf = io.BytesIO()
    img.save(buf, format="PNG", compress_level=compress_level)
    return buf.getvalue()


@pytest.fixture
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    schema = f"test_{uuid4().hex[:16]}"
    base_url = make_url(_test_database_base_url()).set(drivername="postgresql+psycopg")
    admin_engine = create_engine(base_url.render_as_string(hide_password=False), isolation_level="AUTOCOMMIT")
    with admin_engine.connect() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))

    schema_url = base_url.update_query_dict({"options": f"-csearch_path={schema}"}).render_as_string(hide_password=False)
    monkeypatch.setenv("DATABASE_URL", schema_url)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.setenv("SANDBOX_URL", "")
    monkeypatch.delenv("V1_IMAGES_DIR", raising=False)
    reset_endpoint_cache()
    reset_engine()

    alembic_ini = Path(__file__).resolve().parents[1] / "alembic.ini"
    cfg = Config(str(alembic_ini))
    cfg.set_main_option("script_location", str(Path(__file__).resolve().parents[1] / "migrations"))
    schema_engine = create_engine(schema_url)
    try:
        with schema_engine.begin() as conn:
            conn.execute(text(f'SET LOCAL search_path TO "{schema}"'))
            cfg.attributes["connection"] = conn
            command.upgrade(cfg, "head")
        yield tmp_path
    finally:
        reset_endpoint_cache()
        reset_engine()
        schema_engine.dispose()
        with admin_engine.connect() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        admin_engine.dispose()


@pytest.fixture
def pi_transcript(monkeypatch):
    """Play provider fixtures through real preparation tools without a live Pi daemon."""
    import json
    from app.collection import preparation
    from app.llm import client, pi_runner

    class Transcript:
        def __init__(self, *, stage, toolbox, schema_name, max_turns, **kwargs):
            self.stage, self.toolbox = stage, toolbox
            self.name, self.limit = schema_name, max_turns

        def close(self):
            pass

        def run(self, prompt, progress_cb=None):
            history = []
            for turn in range(1, self.limit + 1):
                preparation.current().consume("turns", stage=self.stage)
                if progress_cb:
                    progress_cb(self.stage, f"第 {turn}/{self.limit} 轮，试跑 {self.toolbox.test_calls} 次",
                                turn, self.limit, {})
                response = client.responses_request_with_fallback(
                    "https://api.example.invalid/v1", "test-key", self.name,
                    {"text": {"format": {"name": self.name}}, "input": history},
                )
                for event in response["output"]:
                    if event["type"] == "message":
                        return json.loads(event["content"][0]["text"])
                    result = self.toolbox.call(event["name"], json.loads(event["arguments"]))
                    history.append({"type": "function_call_output", "output": json.dumps(result)})
            raise AssertionError("transcript exhausted")

    monkeypatch.setattr(pi_runner, "PiTaskClient", Transcript)
