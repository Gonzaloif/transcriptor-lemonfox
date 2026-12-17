# -*- coding: utf-8 -*-
"""Manejadores de trabajos de la cola."""

import logging
import os
from pathlib import Path

import access
import audio
import glossary
import lemonfox
import store
import textproc
import youtube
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


def _reserve(job, seconds):
    try:
        uid = access.check_and_reserve(access.entry_for_label(job["code_label"]), seconds, "transcripcion")
    except access.LimitReached as e:
        raise UserError(str(e))
    store.update_job(job["id"], usage_id=uid, seconds=seconds)
    return uid


@handler("youtube")
def transcribe_youtube(job, progress):
    params = job["params"]
    vid = params["video_id"]
    progress.stage("downloading")
    info, title, path, reserved = None, None, None, False
    try:
        if youtube.ytdlp_enabled():
            try:
                info = youtube.fetch_info(vid)
                title = info.get("title")
            except youtube.YoutubeError as e:
                if str(e) == "live":
                    raise UserError("No se pueden transcribir transmisiones en vivo. Espera a que termine.")
                log.warning("yt-dlp no pudo leer %s: %s", vid, e)
        if info and info.get("duration"):
            _reserve(job, float(info["duration"]))  # tope revisado antes de descargar
            reserved = True
        store.update_job(job["id"], filename=youtube.safe_title(title) if title else None)

        # Vía rápida: subtítulos publicados por el autor, en el idioma pedido.
        if info and youtube.subtitles_enabled() and not params.get("speaker_labels"):
            code = youtube.pick_subtitle_lang(info, params.get("language"))
            text = youtube.download_subtitles(vid, code) if code else None
            if text and len(text.split()) >= 5:
                job = store.get_job(job["id"])
                _settle_usage(job, 0)
                store.update_job(job["id"], status="done", stage="done", text=text,
                                 note="Texto tomado de los subtítulos que el autor publicó en el video "
                                      "(sin costo de transcripción).")
                return

        if info:
            try:
                path = youtube.download_audio_ytdlp(vid)
            except youtube.YoutubeError as e:
                log.warning("yt-dlp no pudo descargar %s: %s", vid, e)
        if path is None and youtube.rapidapi_key():
            try:
                path, t2 = youtube.download_audio_rapidapi(vid)
                title = title or t2
            except youtube.YoutubeError as e:
                log.warning("RapidAPI no pudo descargar %s: %s", vid, e)
        if path is None:
            raise UserError(youtube.MANUAL_FALLBACK)

        duration = audio.probe_duration(path)
        if duration is None:
            raise UserError("El audio descargado no se pudo leer.")
        if not reserved:
            _reserve(job, duration)
            reserved = True
        store.update_job(job["id"], filename=youtube.safe_title(title), seconds=duration)
        job = store.get_job(job["id"])
        transcribe_file(job, progress, path)
    except UserError:
        j = store.get_job(job["id"])
        if reserved and j.get("usage_id") and j.get("stage") == "downloading":
            store.delete_usage(j["usage_id"])  # falló antes de enviar a Lemonfox: no se cobra
        raise
    finally:
        _unlink([path])
