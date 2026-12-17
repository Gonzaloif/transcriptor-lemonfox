import io
import time

import pytest

import access
import store
import worker


def upload(client, path, code=None, name=None):
    headers = {"X-Access-Code": code} if code else {}
    with open(path, "rb") as f:
        return client.post("/api/transcribe", headers=headers,
                           data={"file": (io.BytesIO(f.read()), name or path.name), "language": "spanish"},
                           content_type="multipart/form-data")


def test_parse_codes():
    codes = access.parse_codes("Dirección Nacional:abc:40; Rama Madres:xyz\n solo")
    assert codes[0] == {"label": "Dirección Nacional", "code": "abc", "hours": 40.0}
    assert codes[1]["label"] == "Rama Madres" and codes[1]["hours"] is None
    assert codes[2]["code"] == "solo"


def test_abierta_sin_codigos(client, tone, monkeypatch):
    monkeypatch.setattr("lemonfox.transcribe", lambda *a, **k: ("hola", None))
    r = client.get("/api/status").get_json()
    assert r["access_required"] is False
    r = upload(client, tone)
    assert r.status_code == 200, r.get_json()


def test_codigo_exigido(client, tone, monkeypatch):
    monkeypatch.setenv("ACCESS_CODES", "Comunidad A:clave-a, Comunidad B:clave-b")
    assert client.get("/api/status").get_json()["access_required"] is True
    assert upload(client, tone).status_code == 401
    assert upload(client, tone, code="mala").status_code == 401
    r = client.post("/api/access", headers={"X-Access-Code": "clave-b"})
    assert r.status_code == 200 and r.get_json()["label"] == "Comunidad B"
    assert upload(client, tone, code="clave-a").status_code == 200


def test_trabajo_solo_visible_para_su_codigo(client, tone, monkeypatch):
    monkeypatch.setenv("ACCESS_CODES", "A:clave-a, B:clave-b")
    job_id = upload(client, tone, code="clave-a").get_json()["job_id"]
    assert client.get("/api/job/" + job_id, headers={"X-Access-Code": "clave-a"}).status_code == 200
    assert client.get("/api/job/" + job_id, headers={"X-Access-Code": "clave-b"}).status_code == 404


def test_rechaza_no_audio(client, tmp_path):
    p = tmp_path / "nota.m4a"
    p.write_text("esto no es audio")
    r = upload(client, p)
    assert r.status_code == 400


def test_tope_por_codigo(client, tone, monkeypatch):
    monkeypatch.setenv("ACCESS_CODES", "A:clave-a, B:clave-b")
    monkeypatch.setenv("MONTHLY_HOURS_PER_CODE", "0.001")  # 3,6 segundos
    assert upload(client, tone, code="clave-a").status_code == 200  # 3 s, cabe
    r = upload(client, tone, code="clave-a")  # 6 s > 3,6 s
    assert r.status_code == 429 and r.get_json()["limit"] is True
    assert "tope" in r.get_json()["error"] or "queda" in r.get_json()["error"]
    assert upload(client, tone, code="clave-b").status_code == 200  # otro código, otro tope


def test_tope_individual_en_codigo(client, tone, monkeypatch):
    monkeypatch.setenv("ACCESS_CODES", "A:clave-a:0.0005")
    assert upload(client, tone, code="clave-a").status_code == 429


def test_tope_global(client, tone, monkeypatch):
    monkeypatch.setenv("MONTHLY_HOURS_GLOBAL", "0.001")
    assert upload(client, tone).status_code == 200
    r = upload(client, tone)
    assert r.status_code == 429


def test_tope_global_agotado_mensaje(client, tone, monkeypatch):
    monkeypatch.setenv("MONTHLY_HOURS_GLOBAL", "1")
    store.add_usage("abierto", 3600, "transcripcion")
    r = upload(client, tone)
    assert r.status_code == 429
    assert "próximo mes" in r.get_json()["error"]


def test_consumo_es_mensual(monkeypatch):
    store.add_usage("A", 3600, "transcripcion", ts=time.time() - 40 * 86400)
    assert store.used_seconds(code_label="A") == 0


def test_cola_justa_entre_codigos(client, tone, monkeypatch):
    monkeypatch.setenv("ACCESS_CODES", "A:clave-a, B:clave-b")
    a1 = upload(client, tone, code="clave-a").get_json()["job_id"]
    a2 = upload(client, tone, code="clave-a").get_json()["job_id"]
    b1 = upload(client, tone, code="clave-b").get_json()["job_id"]
    first = store.claim_next_job()
    assert first["id"] == a1
    # con A ocupado, el siguiente debe ser de B aunque a2 sea más antiguo
    second = store.claim_next_job()
    assert second["id"] == b1
    r = client.get("/api/job/" + a2, headers={"X-Access-Code": "clave-a"}).get_json()
    assert r["stage"] == "queued" and r["queue_position"] == 0


def test_trabajo_completo_y_consulta(client, tone, monkeypatch):
    monkeypatch.setattr("lemonfox.transcribe", lambda *a, **k: ("texto de prueba", None))
    job_id = upload(client, tone).get_json()["job_id"]
    worker.run_job(store.claim_next_job())
    r = client.get("/api/job/" + job_id).get_json()
    assert r["status"] == "done" and r["text"] == "texto de prueba"
    assert store.used_seconds() == pytest.approx(3, abs=0.2)
    assert not list(store.tmp_dir().iterdir()), "el audio no debe quedar en el servidor"


def test_error_devuelve_consumo(client, tone, monkeypatch):
    monkeypatch.setattr("lemonfox.transcribe", lambda *a, **k: (None, "falló"))
    job_id = upload(client, tone).get_json()["job_id"]
    worker.run_job(store.claim_next_job())
    r = client.get("/api/job/" + job_id).get_json()
    assert r["status"] == "error" and "falló" in r["error"]
    assert store.used_seconds() == 0


def test_textos_se_borran(client, tone, monkeypatch):
    monkeypatch.setattr("lemonfox.transcribe", lambda *a, **k: ("secreto", None))
    job_id = upload(client, tone).get_json()["job_id"]
    worker.run_job(store.claim_next_job())
    store.update_job(job_id, finished_at=time.time() - 7 * 3600)
    store.expire_texts(6 * 3600)
    job = store.get_job(job_id)
    assert job["text"] is None and job["filename"] is None and job["status"] == "expired"
    r = client.get("/api/job/" + job_id).get_json()
    assert r["status"] == "expired"


def test_reinicio_marca_interrumpidos(client, tone):
    job_id = upload(client, tone).get_json()["job_id"]
    assert store.used_seconds() > 0
    worker.recover_after_restart()
    job = store.get_job(job_id)
    assert job["status"] == "error" and "reinició" in job["error"]
    assert store.used_seconds() == 0


def test_cola_no_bloquea_consultas(tmp_path, monkeypatch):
    """Con un trabajo lento en proceso, subir y consultar responde de inmediato."""
    import threading
    import server
    from conftest import make_tone
    monkeypatch.setattr("lemonfox.transcribe", lambda *a, **k: (time.sleep(3), ("lento", None))[1])
    c = server.app.test_client()
    t = make_tone(tmp_path / "t.m4a", 2)
    j1 = upload(c, t).get_json()["job_id"]
    runner = threading.Thread(target=lambda: worker.run_job(store.claim_next_job()))
    runner.start()
    time.sleep(0.3)
    t0 = time.time()
    j2 = upload(c, t).get_json()["job_id"]
    r = c.get("/api/job/" + j2).get_json()
    assert time.time() - t0 < 2
    assert r["stage"] == "queued"
    assert c.get("/api/job/" + j1).get_json()["stage"] == "transcribing"
    runner.join()
