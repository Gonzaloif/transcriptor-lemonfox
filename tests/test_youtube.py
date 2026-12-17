import os
import shutil

import pytest

import store
import worker
import youtube
from conftest import make_tone


@pytest.mark.parametrize("url,vid", [
    ("https://www.youtube.com/watch?v=jNQXAC9IVRw", "jNQXAC9IVRw"),
    ("youtube.com/watch?v=jNQXAC9IVRw&t=30s", "jNQXAC9IVRw"),
    ("https://youtu.be/jNQXAC9IVRw?si=abc", "jNQXAC9IVRw"),
    ("https://m.youtube.com/shorts/jNQXAC9IVRw", "jNQXAC9IVRw"),
    ("https://www.youtube.com/live/jNQXAC9IVRw", "jNQXAC9IVRw"),
    ("https://evil.com/watch?v=jNQXAC9IVRw", None),
    ("https://youtube.com.evil.com/watch?v=jNQXAC9IVRw", None),
    ("https://www.youtube.com/watch?v=corto", None),
])
def test_extract_id(url, vid):
    assert youtube.extract_video_id(url) == vid


def test_vtt_a_texto():
    vtt = """WEBVTT
Kind: captions
Language: es

00:00:01.000 --> 00:00:03.000
Queridos hermanos,

00:00:03.000 --> 00:00:05.000
Queridos hermanos,
<c>hoy</c> celebramos la Alianza.
"""
    assert youtube.vtt_to_text(vtt) == "Queridos hermanos, hoy celebramos la Alianza."


def test_elige_subtitulos_manuales():
    info = {"subtitles": {"es-419": [{}], "en": [{}]}, "automatic_captions": {"es": [{}]}}
    assert youtube.pick_subtitle_lang(info, "spanish") == "es-419"
    assert youtube.pick_subtitle_lang({"automatic_captions": {"es": [{}]}}, "spanish") is None


def post(client, url="https://youtu.be/jNQXAC9IVRw", **extra):
    return client.post("/api/transcribe-url", json={"url": url, "language": "spanish", **extra})


def test_url_invalida(client):
    assert post(client, "https://vimeo.com/123").status_code == 400


def test_via_subtitulos(client, monkeypatch):
    monkeypatch.setattr(youtube, "fetch_info", lambda v: {"title": "Charla", "duration": 600,
                                                           "subtitles": {"es": [{}]}})
    monkeypatch.setattr(youtube, "download_subtitles", lambda v, c: "uno dos tres cuatro cinco seis")
    job_id = post(client).get_json()["job_id"]
    worker.run_job(store.claim_next_job())
    d = client.get("/api/job/" + job_id).get_json()
    assert d["status"] == "done" and d["text"].startswith("uno") and "subtítulos" in d["note"]
    assert d["filename"] == "Charla"
    assert store.used_seconds() == 0


def test_respaldo_rapidapi(client, monkeypatch, tmp_path):
    def falla(v):
        raise youtube.YoutubeError("Sign in to confirm you're not a bot")
    monkeypatch.setattr(youtube, "fetch_info", falla)
    monkeypatch.setenv("RAPIDAPI_KEY", "prueba")
    src = make_tone(tmp_path / "a.mp3", 4)

    def rapid(v):
        dst = str(store.tmp_dir() / "rapid.mp3")
        shutil.copy(src, dst)
        return dst, "Título RapidAPI"
    monkeypatch.setattr(youtube, "download_audio_rapidapi", rapid)
    monkeypatch.setattr("lemonfox.transcribe", lambda *a, **k: ("texto del video", None))
    job_id = post(client).get_json()["job_id"]
    worker.run_job(store.claim_next_job())
    d = client.get("/api/job/" + job_id).get_json()
    assert d["status"] == "done" and d["text"] == "texto del video"
    assert d["filename"] == "Título RapidAPI"
    assert store.used_seconds() == pytest.approx(4, abs=0.3)
    assert not list(store.tmp_dir().iterdir())


def test_ambas_fallan_mensaje_honesto(client, monkeypatch):
    def falla(*a):
        raise youtube.YoutubeError("bloqueado")
    monkeypatch.setattr(youtube, "fetch_info", falla)
    monkeypatch.setattr(youtube, "download_audio_rapidapi", falla)
    monkeypatch.setenv("RAPIDAPI_KEY", "prueba")
    job_id = post(client).get_json()["job_id"]
    worker.run_job(store.claim_next_job())
    d = client.get("/api/job/" + job_id).get_json()
    assert d["status"] == "error" and "Archivo de audio" in d["error"]
    assert store.used_seconds() == 0


def test_tope_antes_de_descargar(client, monkeypatch):
    monkeypatch.setenv("MONTHLY_HOURS_GLOBAL", "0.5")
    monkeypatch.setattr(youtube, "fetch_info", lambda v: {"title": "Larga", "duration": 3 * 3600, "subtitles": {}})
    called = []
    monkeypatch.setattr(youtube, "download_audio_ytdlp", lambda v: called.append(v))
    job_id = post(client).get_json()["job_id"]
    worker.run_job(store.claim_next_job())
    d = client.get("/api/job/" + job_id).get_json()
    assert d["status"] == "error" and "tope" in d["error"]
    assert not called


@pytest.mark.skipif(os.environ.get("RUN_NET") != "1", reason="red: RUN_NET=1 para probar contra YouTube")
def test_ytdlp_de_verdad(client, monkeypatch):
    monkeypatch.setenv("YOUTUBE_USE_SUBTITLES", "0")
    seen = {}

    def fake(path, name, *a, **k):
        import audio
        seen["dur"] = audio.probe_duration(path)
        return "zoológico", None
    monkeypatch.setattr("lemonfox.transcribe", fake)
    job_id = post(client, "https://www.youtube.com/watch?v=jNQXAC9IVRw").get_json()["job_id"]
    worker.run_job(store.claim_next_job())
    d = client.get("/api/job/" + job_id).get_json()
    assert d["status"] == "done", d
    assert d["filename"] == "Me at the zoo" and 17 < seen["dur"] < 21


@pytest.mark.skipif(os.environ.get("RUN_NET") != "1", reason="red")
def test_subtitulos_de_verdad(client):
    job_id = client.post("/api/transcribe-url", json={"url": "https://youtu.be/jNQXAC9IVRw",
                                                       "language": "english"}).get_json()["job_id"]
    worker.run_job(store.claim_next_job())
    d = client.get("/api/job/" + job_id).get_json()
    assert d["status"] == "done", d
    assert "elephant" in d["text"].lower() and "subtítulos" in d["note"]
