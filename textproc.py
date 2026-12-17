# -*- coding: utf-8 -*-
"""
Texto usable con Claude: ordenar en párrafos, resumen y puntos para WhatsApp.

Modelo por defecto: Claude Haiku 5.5 (claude-haiku-5-5), el más económico
vigente: US$0,10 por millón de tokens de entrada y US$0,50 de salida (para
prompts de hasta 100.000 tokens; los tramos aquí son mucho menores).

El consumo se suma al tope mensual en "horas equivalentes": lo que costó la
llamada dividido por lo que cuesta una hora de Lemonfox (US$0,50 / 3 h).
Ordenar 90 minutos de charla cuesta del orden de US$0,02, unas 0,1 horas.
"""

import logging
import os
import re
import threading
import unicodedata
from concurrent.futures import ThreadPoolExecutor

log = logging.getLogger("transcriptor.textproc")

DEFAULT_MODEL = "claude-haiku-5-5"
ACTIONS = ("parrafos", "resumen", "whatsapp")
MAX_INPUT_CHARS = 400_000

PARAGRAPH_CHUNK = 6000     # caracteres por tramo al ordenar (la salida ≈ la entrada)
SUMMARY_CHUNK = 60000      # caracteres por tramo al resumir textos muy largos


class ProcessError(Exception):
    pass


def api_key():
    return os.environ.get("ANTHROPIC_API_KEY", "").strip()


def available():
    return bool(api_key())


def model():
    return os.environ.get("CLAUDE_MODEL", "").strip() or DEFAULT_MODEL


def _price(name, default):
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return float(default)


def cost_usd(input_tokens, output_tokens):
    return (input_tokens * _price("CLAUDE_USD_PER_MTOK_IN", "0.10")
            + output_tokens * _price("CLAUDE_USD_PER_MTOK_OUT", "0.50")) / 1e6


def equivalent_seconds(input_tokens, output_tokens):
    """Costo de Claude expresado en segundos de audio de Lemonfox."""
    per_hour = _price("LEMONFOX_USD_PER_HOUR", str(0.50 / 3))
    return cost_usd(input_tokens, output_tokens) / per_hour * 3600


_client = None


def client():
    global _client
    if _client is None:
        import anthropic  # importación diferida: sin la clave, ni siquiera se carga
        # base_url explícita para no heredar configuraciones ajenas del entorno.
        _client = anthropic.Anthropic(
            api_key=api_key(),
            base_url=os.environ.get("CLAUDE_API_URL", "").strip() or "https://api.anthropic.com",
            max_retries=3,
            timeout=300,
        )
    return _client


def reset_client():
    global _client
    _client = None


class Meter:
    def __init__(self):
        self.input = 0
        self.output = 0
        self._lock = threading.Lock()

    def add(self, usage):
        with self._lock:
            self.input += getattr(usage, "input_tokens", 0) or 0
            self.output += getattr(usage, "output_tokens", 0) or 0


def call(system, user, meter, max_tokens=8000):
    """Una llamada a Claude. Devuelve el texto o lanza ProcessError si no terminó bien."""
    import anthropic
    kwargs = dict(model=model(), max_tokens=max_tokens, system=system,
                  output_config={"effort": "low"},
                  messages=[{"role": "user", "content": user}])
    try:
        try:
            # Tarea mecánica: sin razonamiento extendido, para que sea rápida y barata.
            resp = client().messages.create(thinking={"type": "disabled"}, **kwargs)
        except anthropic.BadRequestError as e:
            # Si el modelo configurado no acepta desactivar el razonamiento, se reintenta sin ese ajuste.
            log.warning("Reintento sin 'thinking' tras 400: %s", e.message)
            resp = client().messages.create(**kwargs)
    except anthropic.APIStatusError as e:
        log.error("Claude respondió %s: %s", e.status_code, e.message)
        raise ProcessError("El servicio de Claude respondió con un error (%s)." % e.status_code)
    except anthropic.APIConnectionError:
        raise ProcessError("No se pudo conectar con Claude.")
    meter.add(resp.usage)
    if resp.stop_reason in ("max_tokens", "refusal"):
        raise ProcessError("Claude no terminó la respuesta (%s)." % resp.stop_reason)
    return "".join(b.text for b in resp.content if b.type == "text").strip()


# ── División en tramos ──

def split_text(text, size):
    """Divide en tramos de ~size caracteres, cortando en fin de oración o de línea."""
    text = text.strip()
    if len(text) <= size:
        return [text] if text else []
    chunks, start = [], 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            window = text[start + size // 2:end]
            cut = max(window.rfind(". "), window.rfind("? "), window.rfind("! "), window.rfind("\n"))
            if cut >= 0:
                end = start + size // 2 + cut + 1
            else:
                sp = text.rfind(" ", start, end)
                end = sp if sp > start else end
        chunks.append(text[start:end].strip())
        start = end
    return [c for c in chunks if c]


def words(text):
    """Secuencia normalizada de palabras: sin mayúsculas, puntuación ni tildes."""
    t = unicodedata.normalize("NFKD", text.lower())
    t = "".join(ch for ch in t if not unicodedata.combining(ch))
    return re.findall(r"[a-z0-9ñ]+", t)


# ── Acciones ──

PARRAFOS_SYSTEM = (
    "Eres un corrector de transcripciones en español de Chile. Recibes un fragmento de la transcripción "
    "automática de una charla o prédica. Tu única tarea es agregar puntuación (puntos, comas, signos de "
    "interrogación y exclamación), mayúsculas iniciales y dividir en párrafos separados por una línea en "
    "blanco cuando cambia la idea.\n"
    "Reglas estrictas: no cambies, corrijas, quites, agregues ni reordenes ninguna palabra; no resumas; "
    "no agregues títulos ni comentarios. Si hay etiquetas de hablante como [SPEAKER_00], déjalas tal "
    "cual al inicio de su línea. Responde solo con el texto."
)

RESUMEN_SYSTEM = (
    "Eres un asistente del Movimiento de Schoenstatt en Chile. Recibes la transcripción de una charla o "
    "prédica. Escribe en español de Chile, tono sobrio, sin adornos:\n"
    "1. Una línea con un título breve.\n"
    "2. Un resumen de uno a tres párrafos.\n"
    "3. Las ideas principales en una lista con guiones.\n"
    "Respeta los términos propios de Schoenstatt tal como aparecen. No inventes contenido. "
    "Responde solo con el resultado, sin explicaciones."
)

WHATSAPP_SYSTEM = (
    "Eres un asistente del Movimiento de Schoenstatt en Chile. Recibes la transcripción (o notas) de una "
    "charla o prédica. Escribe un mensaje breve para compartir por WhatsApp en español de Chile, tono "
    "sobrio: una primera línea en *negrita* (con asteriscos) con el tema, y luego entre 4 y 7 puntos "
    "breves, cada uno en su línea comenzando con «• ». Sin emojis, sin hashtags, sin saludos ni "
    "despedidas. No inventes contenido. Responde solo con el mensaje."
)

NOTAS_SYSTEM = (
    "Recibes un tramo de la transcripción de una charla larga. Extrae en español, en una lista con "
    "guiones, todas las ideas, citas y ejemplos importantes de este tramo, en orden. No inventes nada."
)


def _paragraphs_chunk(chunk, meter):
    expected = words(chunk)
    for _attempt in range(2):
        try:
            out = call(PARRAFOS_SYSTEM, chunk, meter, max_tokens=max(2000, len(chunk)))
        except ProcessError as e:
            log.warning("Tramo sin ordenar: %s", e)
            return chunk, False
        if words(out) == expected:
            return out, True
    return chunk, False


def paragraphs(text, meter, progress=None):
    """Ordena en párrafos por tramos. Un tramo que cambiaría palabras se deja como estaba."""
    chunks = split_text(text, PARAGRAPH_CHUNK)
    results = [None] * len(chunks)
    done = [0]

    def work(i):
        results[i] = _paragraphs_chunk(chunks[i], meter)
        done[0] += 1
        if progress:
            progress(done[0], len(chunks))

    with ThreadPoolExecutor(max_workers=3) as ex:
        list(ex.map(work, range(len(chunks))))
    kept = sum(1 for _, ok in results if not ok)
    return "\n\n".join(r for r, _ in results), kept, len(chunks)


def _condense(text, meter, progress=None):
    """Para textos muy largos: notas por tramo, para que nada quede fuera del resumen."""
    chunks = split_text(text, SUMMARY_CHUNK)
    if len(chunks) <= 1:
        return text
    notes = []
    for i, c in enumerate(chunks):
        if progress:
            progress(i + 1, len(chunks) + 1)
        notes.append("Tramo %d:\n%s" % (i + 1, call(NOTAS_SYSTEM, c, meter, max_tokens=4000)))
    return "Notas ordenadas de una charla larga:\n\n" + "\n\n".join(notes)


def summary(text, meter, progress=None):
    return call(RESUMEN_SYSTEM, _condense(text, meter, progress), meter, max_tokens=4000)


def whatsapp(text, meter, progress=None):
    return call(WHATSAPP_SYSTEM, _condense(text, meter, progress), meter, max_tokens=1500)


def run(action, text, meter, progress=None):
    """Devuelve (resultado, nota_para_mostrar_o_None)."""
    if action == "parrafos":
        out, kept, total = paragraphs(text, meter, progress)
        note = None
        if kept:
            note = ("%d de %d tramos quedaron como en el original porque ordenarlos habría cambiado palabras."
                    % (kept, total))
        return out, note
    if action == "resumen":
        return summary(text, meter, progress), None
    if action == "whatsapp":
        return whatsapp(text, meter, progress), None
    raise ProcessError("Acción desconocida.")
