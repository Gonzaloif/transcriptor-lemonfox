import io
import os
import subprocess

import audio
import store
import worker
from conftest import make_tone


def streams(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,channels,sample_rate",
                        "-of", "compact", str(path)], capture_output=True, text=True)
    return r.stdout


def test_prepara_mono_sin_video(tmp_path):
    video = tmp_path / "video.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc=d=3:s=320x240",
                    "-f", "lavfi", "-i", "sine=f=300:d=3:sample_rate=44100", "-ac", "2", "-shortest",
                    str(video)], check=True)
    out = audio.prepare(str(video))
    info = streams(out)
    assert "video" not in info
    assert "channels=1" in info and "sample_rate=16000" in info
    os.unlink(out)


def test_una_hora_cabe_en_un_envio():
    # 32 kbps → 14,4 MB por hora: holgadamente bajo los 95 MB.
    assert 3600 * 32000 / 8 < audio.max_bytes() * 0.9


def test_plan_sin_division():
    assert audio.plan_cuts(3600, 15e6, [], max_b=95e6, max_s=10800) == ([], True)


def test_plan_corta_en_silencios():
    sil = [(1190.0, 1191.0), (1203.0, 1205.0), (2398.0, 2399.5)]
    cuts, ok = audio.plan_cuts(3600, 10e6, sil, max_b=95e6, max_s=1300)
    # 3600 / (1300*0,7) → 4 partes de 900 s; ventana ±180 s
    assert len(cuts) == 3
    assert cuts == [900.0, 1800.0, 2700.0] and ok is False  # no hay silencios cerca

    sil = [(880.0, 881.0), (1820.0, 1822.0), (2600.0, 2600.5)]
    cuts, ok = audio.plan_cuts(3600, 10e6, sil, max_b=95e6, max_s=1300)
    assert cuts == [880.5, 1821.0, 2600.25] and ok is True


def test_plan_prefiere_silencio_largo():
    sil = [(590.0, 590.5), (610.0, 612.0)]
    cuts, ok = audio.plan_cuts(1200, 1e6, sil, max_b=95e6, max_s=1000)
    assert ok and cuts == [611.0]


def test_division_real_en_silencios(tmp_path, monkeypatch):
    monkeypatch.setenv("LEMONFOX_MAX_SECONDS", "30")
    src = make_tone(tmp_path / "largo.wav", 60, silences=[(19, 2), (41, 2)])
    prepared = audio.prepare(str(src))
    parts, in_silence = audio.split_on_silence(prepared)
    assert len(parts) == 3 and in_silence
    durs = [audio.probe_duration(p) for p in parts]
    assert abs(sum(durs) - 60) < 0.5
    assert abs(durs[0] - 20) < 0.5 and abs(durs[1] - 22) < 0.5


def test_trabajo_largo_se_divide_y_une(client, tmp_path, monkeypatch):
    monkeypatch.setenv("LEMONFOX_MAX_SECONDS", "30")
    calls = []

    def fake(path, name, *a, **k):
        calls.append((name, round(audio.probe_duration(path))))
        return "parte%d" % len(calls), None
    monkeypatch.setattr("lemonfox.transcribe", fake)
    src = make_tone(tmp_path / "charla.m4a", 60, silences=[(19, 2), (41, 2)])
    with open(src, "rb") as f:
        job_id = client.post("/api/transcribe", data={"file": (io.BytesIO(f.read()), "charla.m4a")},
                             content_type="multipart/form-data").get_json()["job_id"]
    worker.run_job(store.claim_next_job())
    job = client.get("/api/job/" + job_id).get_json()
    assert job["status"] == "done", job
    assert job["text"] == "parte1 parte2 parte3"
    assert [c[0] for c in calls] == ["charla_parte1.mp3", "charla_parte2.mp3", "charla_parte3.mp3"]
    assert job["parts"] == 3
    assert not list(store.tmp_dir().iterdir())
