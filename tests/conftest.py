import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["TRANSCRIPTOR_NO_WORKER"] = "1"

ENV_VARS = ["ACCESS_CODES", "MONTHLY_HOURS_PER_CODE", "MONTHLY_HOURS_GLOBAL", "LEMONFOX_MAX_BYTES",
            "LEMONFOX_MAX_SECONDS", "ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "GLOSSARY_EXTRA",
            "RAPIDAPI_KEY", "TEXT_RETENTION_HOURS"]


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    for v in ENV_VARS:
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("LEMONFOX_API_KEY", "prueba")
    import store
    store.reset_for_tests()
    yield monkeypatch
    store.reset_for_tests()


@pytest.fixture
def client():
    import server
    server.app.config["TESTING"] = True
    return server.app.test_client()


def make_tone(path, seconds, silences=()):
    """Genera un audio de prueba: tono con silencios en los segundos indicados (inicio, dur)."""
    expr = "0.5*sin(2*PI*440*t)"
    for start, dur in silences:
        expr = "if(between(t,%s,%s),0,%s)" % (start, start + dur, expr)
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                    "aevalsrc='%s':s=16000:d=%s" % (expr, seconds), str(path)], check=True)
    return path


@pytest.fixture
def tone(tmp_path):
    return make_tone(tmp_path / "tono.m4a", 3)
