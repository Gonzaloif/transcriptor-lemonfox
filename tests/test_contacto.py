# -*- coding: utf-8 -*-
"""Aviso «¿No tienes código?» en la pantalla de acceso."""


def test_sin_contacto(client, monkeypatch):
    for k in ("CONTACT_NAME", "CONTACT_WHATSAPP", "CONTACT_EMAIL"):
        monkeypatch.delenv(k, raising=False)
    assert client.get("/api/status").get_json()["contact"] is None


def test_con_contacto(client, monkeypatch):
    monkeypatch.setenv("CONTACT_NAME", "Gonzalo")
    monkeypatch.setenv("CONTACT_WHATSAPP", "+56 9 1234 5678")
    monkeypatch.setenv("CONTACT_EMAIL", "no-es-correo")
    c = client.get("/api/status").get_json()["contact"]
    assert c == {"name": "Gonzalo", "whatsapp": "56912345678", "email": ""}
