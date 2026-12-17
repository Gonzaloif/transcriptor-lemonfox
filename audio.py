# -*- coding: utf-8 -*-
"""
Preparación de audio con ffmpeg/ffprobe.

1. Se convierte todo a voz mono comprimida (MP3 16 kHz, 32 kbps), descartando
   el video. Una hora queda en unos 14 MB, así que casi cualquier grabación
   entra en un solo envío a Lemonfox (límite de subida: 100 MB).
2. Solo si aun así excede el tamaño o la duración máxima por envío, se divide
   en partes de largo parecido, cortando en silencios detectados.
"""

import math
import os
import re
import subprocess
import uuid

import store

PREPARED_EXT = ".mp3"
PREPARE_ARGS = ["-vn", "-ac", "1", "-ar", "16000", "-c:a", "libmp3lame", "-b:a", "32k"]


def _env_number(name, default):
    try:
        v = float(os.environ.get(name, ""))
        return v if v > 0 else default
    except ValueError:
        return default


def max_bytes():
    # Lemonfox documenta 100 MB para subida directa; dejamos margen.
    return int(_env_number("LEMONFOX_MAX_BYTES", 95 * 1024 * 1024))


def max_seconds():
    # Tope de duración por envío, para que ninguna solicitud sea eterna.
    return _env_number("LEMONFOX_MAX_SECONDS", 3 * 3600)


def _tmp_path(ext):
    return str(store.tmp_dir() / ("%s%s" % (uuid.uuid4().hex, ext)))


def probe_duration(path):
    """Duración en segundos según ffprobe, o None si no es un audio/video legible."""
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", path],
            capture_output=True, text=True, timeout=60,
        )
        d = float(r.stdout.strip())
        return d if d > 0 else None
    except Exception:
        return None


def has_audio_stream(path):
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index",
             "-of", "csv=p=0", path],
            capture_output=True, text=True, timeout=60,
        )
        return bool(r.stdout.strip())
    except Exception:
        return False


class AudioError(Exception):
    pass


def prepare(src):
    """Convierte a voz mono comprimida. Devuelve la ruta del archivo preparado."""
    out = _tmp_path(PREPARED_EXT)
    r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", src] + PREPARE_ARGS + [out],
                       capture_output=True, text=True, timeout=3600)
    if r.returncode != 0 or not os.path.exists(out) or os.path.getsize(out) == 0:
        if os.path.exists(out):
            os.unlink(out)
        raise AudioError("No se pudo preparar el audio (%s)." % (r.stderr.strip().splitlines() or ["ffmpeg"])[-1][:200])
    return out


def detect_silences(path, noise_db=-35, min_dur=0.4):
    """Lista de (inicio, fin) de silencios según silencedetect."""
    r = subprocess.run(
        ["ffmpeg", "-v", "info", "-nostats", "-i", path, "-af",
         "silencedetect=noise=%sdB:d=%s" % (noise_db, min_dur), "-f", "null", "-"],
        capture_output=True, text=True, timeout=3600,
    )
    silences, start = [], None
    for line in r.stderr.splitlines():
        m = re.search(r"silence_start: (-?[\d.]+)", line)
        if m:
            start = max(0.0, float(m.group(1)))
            continue
        m = re.search(r"silence_end: ([\d.]+)", line)
        if m and start is not None:
            silences.append((start, float(m.group(1))))
            start = None
    return silences


def plan_cuts(duration, size_bytes, silences, max_b=None, max_s=None):
    """
    Decide dónde cortar. Devuelve lista de tiempos de corte (sin 0 ni el final)
    y si todos cayeron en silencio. Partes de largo parecido (70 % de los
    máximos); cada corte se mueve al silencio más largo dentro de ±20 % del
    largo de una parte, así ninguna parte supera el 98 % de los máximos.
    """
    max_b = max_b or max_bytes()
    max_s = max_s or max_seconds()
    n = max(math.ceil(size_bytes / (max_b * 0.7)), math.ceil(duration / (max_s * 0.7)), 1)
    if n <= 1:
        return [], True
    target = duration / n
    window = target * 0.2
    cuts, all_silent, prev = [], True, 0.0
    for k in range(1, n):
        ideal = k * target
        best = None
        for s, e in silences:
            mid = (s + e) / 2
            if abs(mid - ideal) <= window and mid > prev + 1:
                # Preferimos silencios largos y, a igualdad, cercanos al punto ideal.
                score = (e - s) - abs(mid - ideal) / window * 0.2
                if best is None or score > best[0]:
                    best = (score, mid)
        if best is None:
            all_silent = False
            cut = ideal
        else:
            cut = best[1]
        cuts.append(round(cut, 3))
        prev = cut
    return cuts, all_silent


def cut(path, cuts):
    """Corta el archivo preparado en los tiempos dados (sin recodificar)."""
    bounds = [0.0] + list(cuts) + [None]
    parts = []
    for i in range(len(bounds) - 1):
        out = _tmp_path(PREPARED_EXT)
        cmd = ["ffmpeg", "-y", "-v", "error", "-i", path, "-ss", str(bounds[i])]
        if bounds[i + 1] is not None:
            cmd += ["-to", str(bounds[i + 1])]
        cmd += ["-c", "copy", out]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
        if r.returncode != 0 or not os.path.exists(out) or os.path.getsize(out) == 0:
            for p in parts + [out]:
                if os.path.exists(p):
                    os.unlink(p)
            raise AudioError("No se pudo dividir el audio.")
        parts.append(out)
    return parts


def split_on_silence(path):
    """
    Si el archivo preparado excede los máximos, lo divide en silencios.
    Devuelve (lista_de_partes, cortes_en_silencio). Con una sola parte, la lista
    es [path] y no se crean archivos nuevos.
    """
    duration = probe_duration(path) or 0
    size = os.path.getsize(path)
    if size <= max_bytes() * 0.9 and duration <= max_seconds() * 0.9:
        return [path], True
    silences = detect_silences(path)
    if not silences:
        silences = detect_silences(path, noise_db=-28, min_dur=0.3)
    cuts, all_silent = plan_cuts(duration, size, silences)
    if not cuts:
        return [path], True
    return cut(path, cuts), all_silent
