import io
import threading
import time

import pytest

import store
import worker


@pytest.fixture
def running_worker():
    stop = threading.Event()

    def loop():
        while not stop.is_set():
            job = store.claim_next_job()
            if job:
                worker.run_job(job)
            else:
                time.sleep(0.1)
    t = threading.Thread(target=loop, daemon=True)
    t.start()
    yield
    stop.set()
    t.join()


def send(client, tone, **form):
    with open(tone, "rb") as f:
        data = {"file": (io.BytesIO(f.read()), "Grabación.m4a"), **form}
    return client.post("/api/atajo", data=data, content_type="multipart/form-data")


def test_atajo_devuelve_texto(client, tone, monkeypatch, running_worker):
    monkeypatch.setenv("ACCESS_CODES", "A:clave-a")
    monkeypatch.setattr("lemonfox.transcribe", lambda *a, **k: ("Hola, comunidad.", None))
    r = send(client, tone, codigo="clave-a")
    assert r.status_code == 200 and r.mimetype == "text/plain"
    assert r.get_data(as_text=True) == "Hola, comunidad."


def test_atajo_codigo_malo_texto_plano(client, tone, monkeypatch):
    monkeypatch.setenv("ACCESS_CODES", "A:clave-a")
    r = send(client, tone, codigo="otra")
    assert r.status_code == 401 and "codigo" in r.get_data(as_text=True)


def test_atajo_largo_devuelve_enlace(client, tone, monkeypatch, running_worker):
    monkeypatch.setenv("ATAJO_WAIT_SECONDS", "0.5")
    monkeypatch.setattr("lemonfox.transcribe", lambda *a, **k: (time.sleep(2), ("listo al final", None))[1])
    r = send(client, tone)
    assert r.status_code == 202
    link = r.get_data(as_text=True).strip().splitlines()[-1]
    job_id = link.rsplit("/", 1)[-1]
    assert client.get("/r/" + job_id).status_code == 200
    for _ in range(50):
        d = client.get("/api/result/" + job_id).get_json()
        if d["status"] == "done":
            break
        time.sleep(0.2)
    assert d["text"] == "listo al final"


def test_resultado_solo_para_atajo(client, tone, monkeypatch):
    monkeypatch.setattr("lemonfox.transcribe", lambda *a, **k: ("x", None))
    with open(tone, "rb") as f:
        job_id = client.post("/api/transcribe", data={"file": (io.BytesIO(f.read()), "a.m4a")},
                             content_type="multipart/form-data").get_json()["job_id"]
    assert client.get("/api/result/" + job_id).status_code == 404


def test_paginas_instalables(client):
    m = client.get("/manifest.webmanifest")
    assert m.status_code == 200 and m.get_json()["display"] == "standalone"
    assert client.get("/static/icon-512.png").status_code == 200
    html = client.get("/").get_data(as_text=True)
    assert 'rel="manifest"' in html and "apple-mobile-web-app-capable" in html
    assert "Atajo" in client.get("/ayuda").get_data(as_text=True)
