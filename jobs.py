# -*- coding: utf-8 -*-
"""Manejadores de trabajos de la cola."""

import os
from pathlib import Path

import audio
import lemonfox
import store
from worker import UserError, handler


def lemonfox_max_bytes():
    try:
        return int(float(os.environ.get("LEMONFOX_MAX_BYTES", "")) )
    except ValueError:
        return 23 * 1024 * 1024


def _settle_usage(job, sent_seconds):
    """Ajusta la reserva de consumo a lo que efectivamente se envió."""
    uid = job.get("usage_id")
    if not uid:
        return
    if sent_seconds <= 0:
        store.delete_usage(uid)
    else:
        store.set_usage(uid, sent_seconds)


@handler("audio")
def transcribe_audio(job, progress):
    params = job["params"]
    src = job["tmp_path"]
    filename = job.get("filename") or "audio"
    ext = Path(src).suffix.lower()
    total = float(job.get("seconds") or 0)
    chunks = []
    sent = 0.0
    try:
        progress.stage("preparing")
        if os.path.getsize(src) > lemonfox_max_bytes():
            chunks = audio.split_fixed(src, ext, chunk_secs=600) or []
        pieces = chunks or [src]
        texts = []
        for i, piece in enumerate(pieces):
            progress.stage("transcribing", i + 1, len(pieces))
            name = "%s_parte%d%s" % (Path(filename).stem, i + 1, ext) if chunks else (Path(filename).stem + ext)
            text, err = lemonfox.transcribe(piece, name, params.get("language"), params.get("speaker_labels"))
            if err:
                _settle_usage(job, sent)
                if len(pieces) > 1:
                    raise UserError("Error en la parte %d de %d: %s" % (i + 1, len(pieces), err))
                raise UserError(err)
            sent += (audio.probe_duration(piece) or 0) if chunks else total
            texts.append(text)
        _settle_usage(job, max(sent, total))
        store.update_job(job["id"], status="done", stage="done", text="\n".join(texts))
    finally:
        for c in chunks:
            try:
                os.unlink(c)
            except OSError:
                pass
