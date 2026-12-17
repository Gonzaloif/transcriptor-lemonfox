# -*- coding: utf-8 -*-
"""Manejadores de trabajos de la cola."""

import logging
import os
from pathlib import Path

import audio
import glossary
import lemonfox
import store
import textproc
from worker import UserError, handler

log = logging.getLogger("transcriptor.jobs")


def _settle_usage(job, sent_seconds):
    """Ajusta la reserva de consumo a lo que efectivamente se envió."""
    uid = job.get("usage_id")
    if not uid:
        return
    if sent_seconds <= 0:
        store.delete_usage(uid)
    else:
        store.set_usage(uid, sent_seconds)


def _unlink(paths):
    for p in paths:
        try:
            if p and os.path.exists(p):
                os.unlink(p)
        except OSError:
            pass


def transcribe_file(job, progress, src):
    """Prepara, divide si hace falta y transcribe. Guarda el resultado en el trabajo."""
    params = job["params"]
    stem = Path(job.get("filename") or "audio").stem or "audio"
    prepared, pieces = None, []
    sent = 0.0
    try:
        progress.stage("preparing")
        try:
            prepared = audio.prepare(src)
        except audio.AudioError as e:
            _settle_usage(job, 0)
            raise UserError(str(e))
        _unlink([src])  # el original ya no se necesita
        pieces, in_silence = audio.split_on_silence(prepared)
        if len(pieces) > 1:
            log.info("Trabajo %s dividido en %d partes (cortes en silencio: %s)", job["id"], len(pieces), in_silence)
        texts = []
        for i, piece in enumerate(pieces):
            progress.stage("transcribing", i + 1, len(pieces))
            name = "%s_parte%d.mp3" % (stem, i + 1) if len(pieces) > 1 else stem + ".mp3"
            prompt = glossary.build_prompt(params.get("language"), params.get("names"),
                                           texts[-1] if texts else None)
            text, err = lemonfox.transcribe(piece, name, params.get("language"), params.get("speaker_labels"),
                                            prompt=prompt)
            if err:
                _settle_usage(job, sent)
                if len(pieces) > 1:
                    raise UserError("Error en la parte %d de %d: %s" % (i + 1, len(pieces), err))
                raise UserError(err)
            sent += audio.probe_duration(piece) or 0
            texts.append(text.strip())
        _settle_usage(job, max(sent, float(job.get("seconds") or 0)))
        store.update_job(job["id"], status="done", stage="done", text=("\n" if params.get("speaker_labels") else " ").join(t for t in texts if t))
    finally:
        _unlink([prepared] + [p for p in pieces if p != prepared])


@handler("audio")
def transcribe_audio(job, progress):
    transcribe_file(job, progress, job["tmp_path"])


@handler("texto")
def process_text(job, progress):
    params = job["params"]
    action = params.get("action")
    meter = textproc.Meter()
    progress.stage("processing_text")
    try:
        result, note = textproc.run(action, params.get("text") or "",
                                    meter, lambda n, m: progress.stage("processing_text", n, m))
    except textproc.ProcessError as e:
        raise UserError(str(e))
    finally:
        secs = textproc.equivalent_seconds(meter.input, meter.output)
        if secs > 0:
            store.add_usage(job["code_label"], secs, "texto")
        log.info("Texto %s: %d tokens entrada, %d salida (US$%.4f)", action, meter.input, meter.output,
                 textproc.cost_usd(meter.input, meter.output))
    store.update_job(job["id"], status="done", stage="done", text=result, note=note, params="{}")
