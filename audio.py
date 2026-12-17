# -*- coding: utf-8 -*-
"""Utilidades de audio con ffmpeg/ffprobe."""

import math
import os
import subprocess
import tempfile

import store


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


def split_fixed(path, ext, chunk_secs=600):
    """Divide en tramos fijos (método anterior). Devuelve lista de rutas temporales o None."""
    duration = probe_duration(path)
    if duration is None:
        return None
    n = math.ceil(duration / chunk_secs)
    if n <= 1:
        return None
    chunks = []
    for i in range(n):
        tmp = tempfile.NamedTemporaryFile(suffix=ext, delete=False, dir=str(store.tmp_dir()))
        tmp.close()
        subprocess.run(
            ["ffmpeg", "-y", "-i", path, "-ss", str(i * chunk_secs), "-t", str(chunk_secs),
             "-acodec", "copy", tmp.name],
            capture_output=True, timeout=300,
        )
        if os.path.getsize(tmp.name) > 0:
            chunks.append(tmp.name)
        else:
            os.unlink(tmp.name)
    return chunks or None
