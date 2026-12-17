import glossary


def test_glosario_en_espanol():
    p = glossary.build_prompt("spanish")
    for t in ["Kentenich", "Alianza de Amor", "Capital de Gracias", "Bellavista", "Madre Tres Veces Admirable"]:
        assert t in p


def test_otro_idioma_sin_glosario():
    assert glossary.build_prompt("english") is None
    assert "Ana" in glossary.build_prompt("english", names="Ana")


def test_extra_y_nombres_al_final(monkeypatch):
    monkeypatch.setenv("GLOSSARY_EXTRA", "Campanario,\nNuevo Belén")
    p = glossary.build_prompt("spanish", names="P. Juan Pérez")
    assert "Campanario, Nuevo Belén" in p
    assert p.endswith("Nombres en esta grabación: P. Juan Pérez.")


def test_largo_acotado_y_conserva_final(monkeypatch):
    monkeypatch.setenv("GLOSSARY_EXTRA", ", ".join("término%d" % i for i in range(300)))
    p = glossary.build_prompt("spanish", names="Nombre Final", previous_text="fin de la parte anterior")
    assert len(p) <= glossary.MAX_PROMPT_CHARS
    assert p.endswith("fin de la parte anterior")
    assert "Nombre Final" in p


def test_prompt_llega_a_lemonfox(client, tone, monkeypatch):
    import io
    import store
    import worker
    seen = {}
    monkeypatch.setattr("lemonfox.transcribe", lambda *a, **k: (seen.update(k), ("ok", None))[1])
    with open(tone, "rb") as f:
        client.post("/api/transcribe", data={"file": (io.BytesIO(f.read()), "a.m4a"), "names": "Hna. Marta"},
                    content_type="multipart/form-data")
    worker.run_job(store.claim_next_job())
    assert "Kentenich" in seen["prompt"] and seen["prompt"].endswith("Hna. Marta.")
