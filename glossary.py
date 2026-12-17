# -*- coding: utf-8 -*-
"""
Vocabulario propio para guiar a Whisper (parámetro `prompt` de Lemonfox).

Lemonfox documenta `prompt` como "texto para guiar el estilo de la
transcripción o continuar una transcripción anterior", en el mismo idioma del
audio. Whisper solo considera el final del prompt (~224 tokens), por eso:
  - el glosario es compacto,
  - los nombres propios de la grabación van al final,
  - en audios divididos se agrega al final el cierre de la parte anterior.
"""

import os
import re

DEFAULT_TERMS = [
    "Schoenstatt", "padre José Kentenich", "Alianza de Amor", "Santuario", "Santuario Hogar",
    "Santuario Cenáculo de Bellavista", "Capital de Gracias", "Madre Tres Veces Admirable",
    "Mater", "Rama", "Federación", "Instituto", "Movimiento Apostólico de Schoenstatt",
    "Hermanas de María", "Padres de Schoenstatt", "Peregrina", "Coronación", "Poder en Blanco",
    "Inscriptio", "Ideal Personal", "fe práctica en la Divina Providencia", "Vallendar",
    "Santuario Original", "Padre y Fundador",
]

MAX_PROMPT_CHARS = 900
MAX_NAMES_CHARS = 300
SPANISH = ("spanish", "castilian", "")


def _clean(s):
    items = [re.sub(r"\s+", " ", x).strip(" .;") for x in re.split(r"[,\n]+", s or "")]
    return ", ".join(x for x in items if x)


def extra_terms():
    return _clean(os.environ.get("GLOSSARY_EXTRA", ""))


def build_prompt(language, names=None, previous_text=None):
    """Arma el prompt. Devuelve None si no hay nada que enviar."""
    pieces = []
    if (language or "") in SPANISH:
        terms = ", ".join(DEFAULT_TERMS)
        extra = extra_terms()
        if extra:
            terms += ", " + extra
        pieces.append("Charla de Schoenstatt Chile. Términos: %s." % terms)
    names = _clean(names)[:MAX_NAMES_CHARS]
    if names:
        pieces.append("Nombres en esta grabación: %s." % names)
    prompt = " ".join(pieces)
    if previous_text:
        prev = re.sub(r"\s+", " ", previous_text).strip()
        tail = prev[-200:]
        if len(prev) > 200 and " " in tail:
            tail = tail[tail.find(" ") + 1:]
        prompt = (prompt + " " + tail).strip()
    if len(prompt) > MAX_PROMPT_CHARS:
        # Se conserva el final, que es lo que Whisper realmente usa.
        prompt = prompt[-MAX_PROMPT_CHARS:]
        prompt = prompt[prompt.find(" ") + 1:]
    return prompt or None
