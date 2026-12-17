import threading

import pytest
from werkzeug.serving import make_server

import store
import textproc
import worker

LARGO = " ".join("palabra%d" % i for i in range(3000))


@pytest.fixture
def fake_claude(monkeypatch):
    """Levanta el simulador en un puerto libre y apunta el SDK oficial a él."""
    import fake_claude
    srv = make_server("127.0.0.1", 0, fake_claude.app)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("ANTHROPIC_API_KEY", "prueba")
    monkeypatch.setenv("CLAUDE_API_URL", "http://127.0.0.1:%d" % srv.server_port)
    monkeypatch.setenv("FAKE_DELAY", "0")
    textproc.reset_client()
    fake_claude.LOG.clear()
    yield fake_claude
    srv.shutdown()
    textproc.reset_client()


def test_sin_clave_no_hay_botones(client):
    assert client.get("/api/status").get_json()["features"]["claude"] is False
    r = client.post("/api/process", json={"action": "resumen", "text": "hola"})
    assert r.status_code == 503


def test_division_sin_perder_texto():
    chunks = textproc.split_text(LARGO, 6000)
    assert len(chunks) > 1 and all(len(c) <= 6000 for c in chunks)
    assert textproc.words(" ".join(chunks)) == textproc.words(LARGO)


def test_palabras_normalizadas():
    assert textproc.words("¿Qué es la Alianza?") == textproc.words("que es la alianza")


def test_parrafos_por_tramos_con_sdk(client, fake_claude):
    r = client.post("/api/process", json={"action": "parrafos", "text": LARGO})
    job_id = r.get_json()["job_id"]
    worker.run_job(store.claim_next_job())
    d = client.get("/api/job/" + job_id).get_json()
    assert d["status"] == "done", d
    assert textproc.words(d["text"]) == textproc.words(LARGO)
    assert "\n\n" in d["text"] and d["note"] is None
    assert d["parts"] > 1
    sent = fake_claude.LOG[0]
    assert sent["model"] == "claude-haiku-5-5" and sent["output_config"] == {"effort": "low"}
    assert store.used_seconds() > 0  # cuenta en el tope


def test_parrafos_no_acepta_palabras_cambiadas(monkeypatch):
    monkeypatch.setattr(textproc, "call", lambda s, u, m, max_tokens=0: u.replace("palabra1 ", "cambiada "))
    out, note = textproc.run("parrafos", "palabra1 palabra2 palabra3.", textproc.Meter())
    assert out == "palabra1 palabra2 palabra3." and "1 de 1" in note


def test_resumen_y_whatsapp(client, fake_claude):
    for action, needle in (("resumen", "Resumen simulado"), ("whatsapp", "•")):
        job_id = client.post("/api/process", json={"action": action, "text": LARGO}).get_json()["job_id"]
        worker.run_job(store.claim_next_job())
        d = client.get("/api/job/" + job_id).get_json()
        assert d["status"] == "done" and needle in d["text"]


def test_resumen_texto_muy_largo_usa_tramos(fake_claude):
    texto = " ".join("palabra" for _ in range(30000))  # ~210.000 caracteres
    m = textproc.Meter()
    textproc.summary(texto, m)
    assert len(fake_claude.LOG) == len(textproc.split_text(texto, textproc.SUMMARY_CHUNK)) + 1


def test_texto_respeta_tope(client, fake_claude, monkeypatch):
    monkeypatch.setenv("MONTHLY_HOURS_GLOBAL", "1")
    store.add_usage("abierto", 3600, "transcripcion")
    r = client.post("/api/process", json={"action": "resumen", "text": "hola"})
    assert r.status_code == 429


def test_equivalencia_de_costo():
    # 1 millón de tokens de entrada = US$0,10 = 0,6 horas de Lemonfox (US$0,1667/h)
    assert textproc.equivalent_seconds(1_000_000, 0) == pytest.approx(0.6 * 3600, rel=0.01)
