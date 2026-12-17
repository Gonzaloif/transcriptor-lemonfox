# -*- coding: utf-8 -*-
"""Cliente de la API de transcripción de Lemonfox (compatible con Whisper)."""

import json
import os
import time
from pathlib import Path

import requests

DEFAULT_URL = "https://api.lemonfox.ai/v1/audio/transcriptions"

MIME_MAP = {
    ".m4a": "audio/mp4", ".mp3": "audio/mpeg", ".wav": "audio/wav",
    ".webm": "audio/webm", ".mp4": "audio/mp4", ".ogg": "audio/ogg",
    ".flac": "audio/flac", ".aac": "audio/aac", ".opus": "audio/opus",
}


def api_key():
    return os.environ.get("LEMONFOX_API_KEY", "").strip()


def api_url():
    # Permite usar el endpoint europeo (https://eu-api.lemonfox.ai/...) o un simulador local.
    return os.environ.get("LEMONFOX_URL", "").strip() or DEFAULT_URL


def transcribe(audio_path, filename, language, speaker_labels, prompt=None, retry_wait=8):
    """Envía un archivo a Lemonfox. Devuelve (texto, error)."""
    key = api_key()
    if not key:
        return None, "El servicio de transcripción no está configurado en el servidor."

    response_format = "verbose_json" if speaker_labels else "text"
    ext = Path(filename).suffix.lower()
    mime = MIME_MAP.get(ext, "application/octet-stream")

    data = {"response_format": response_format}
    if language:
        data["language"] = language
    if speaker_labels:
        data["speaker_labels"] = "true"
    if prompt:
        data["prompt"] = prompt
    headers = {"Authorization": "Bearer %s" % key}

    max_attempts = 5
    resp = None
    with open(audio_path, "rb") as f:
        for attempt in range(1, max_attempts + 1):
            f.seek(0)
            files = {"file": (filename, f, mime)}
            try:
                resp = requests.post(api_url(), files=files, data=data, headers=headers, timeout=(30, 1800))
            except requests.exceptions.Timeout:
                if attempt < max_attempts:
                    time.sleep(retry_wait * attempt)
                    continue
                return None, "Lemonfox tardó demasiado en responder."
            except requests.exceptions.ConnectionError:
                if attempt < max_attempts:
                    time.sleep(retry_wait * attempt)
                    continue
                return None, "No se pudo conectar con Lemonfox."

            if resp.status_code == 200:
                break
            if resp.status_code in (429, 500, 502, 503, 504) and attempt < max_attempts:
                time.sleep(retry_wait * attempt)
                continue
            try:
                body = resp.json()
                err = body.get("error")
                msg = (err.get("message") if isinstance(err, dict) else err) or json.dumps(body, ensure_ascii=False)
            except Exception:
                msg = resp.text[:300]
            return None, "Error %d de Lemonfox: %s" % (resp.status_code, msg)

    if resp is None or resp.status_code != 200:
        return None, "No se pudo contactar a Lemonfox."

    if response_format == "text":
        return resp.text.strip(), None
    try:
        rdata = resp.json()
    except Exception:
        return None, "Respuesta inesperada de Lemonfox."
    segments = rdata.get("segments") or rdata.get("data") or []
    lines = []
    for seg in segments:
        spk = seg.get("speaker") or seg.get("speaker_label") or ""
        txt = (seg.get("text") or "").strip()
        if not txt:
            continue
        lines.append(("[%s] " % spk if spk else "") + txt)
    text = "\n".join(lines) if lines else (rdata.get("text") or "").strip()
    return text, None
