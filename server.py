#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Transcriptor Lemonfox — Servidor web
"""

import functools
import logging
import os
import uuid
from pathlib import Path

from flask import Flask, g, jsonify, request, send_from_directory

import access
import audio
import glossary
import jobs  # noqa: F401  (registra los manejadores de la cola)
import lemonfox
import store
import textproc
import youtube
import worker

APP_DIR = Path(__file__).parent.resolve()

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

app = Flask(__name__, static_folder=str(APP_DIR / "static"), static_url_path="/static")
app.config["MAX_CONTENT_LENGTH"] = 500 * 1024 * 1024

AUDIO_EXTS = {".m4a", ".mp3", ".wav", ".webm", ".mp4", ".ogg", ".flac", ".aac", ".mpga", ".opus",
              ".mov", ".mpeg", ".caf", ".3gp", ".amr", ".wma", ".aiff", ".aif"}


# ── Acceso ──

def _client_ip():
    fwd = request.headers.get("X-Forwarded-For", "")
    return (fwd.split(",")[0].strip() if fwd else request.remote_addr) or "?"


def _code_from_request():
    code = request.headers.get("X-Access-Code", "")
    if not code and request.form:
        code = request.form.get("codigo", "") or request.form.get("code", "")
    if not code and request.is_json:
        code = (request.get_json(silent=True) or {}).get("codigo", "")
    return code.strip()


def require_access(fn):
    """Exige un código válido si ACCESS_CODES está definida. Deja la entrada en g.access."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        ip = _client_ip()
        if access.access_required() and access.too_many_failures(ip):
            return jsonify({"error": "Demasiados intentos. Espera unos minutos.", "need_code": True}), 429
        entry = access.resolve(_code_from_request())
        if entry is None:
            access.record_failure(ip)
            return jsonify({"error": "Código de acceso no válido.", "need_code": True}), 401
        g.access = entry
        return fn(*args, **kwargs)
    return wrapper


def _limit_response(e):
    return jsonify({"error": str(e), "limit": True}), 429


# ── Páginas ──

@app.route("/")
def index():
    return send_from_directory(str(APP_DIR / "static"), "index.html")


@app.route("/favicon.ico")
def favicon():
    return send_from_directory(str(APP_DIR / "static"), "favicon.ico", mimetype="image/x-icon")


# ── API ──

@app.route("/api/status", methods=["GET"])
def status():
    return jsonify({
        "ready": bool(lemonfox.api_key()),
        "access_required": access.access_required(),
        "features": {"claude": textproc.available(), "youtube": youtube.available()},
    })


@app.route("/api/access", methods=["POST"])
@require_access
def check_access():
    return jsonify({"ok": True, **access.usage_summary(g.access)})


@app.route("/api/usage", methods=["GET"])
@require_access
def usage():
    return jsonify(access.usage_summary(g.access))


def _save_upload(file_storage):
    name = file_storage.filename or "audio"
    ext = Path(name).suffix.lower()
    if ext not in AUDIO_EXTS:
        ext = ".bin"
    path = str(store.tmp_dir() / ("%s%s" % (uuid.uuid4().hex, ext)))
    file_storage.save(path)
    return path, name


def enqueue_file(entry, file_storage, params):
    """Guarda el audio, valida, reserva consumo y lo pone en cola. Devuelve (job_id, error, http)."""
    try:
        access.check_not_exhausted(entry)
    except access.LimitReached as e:
        return None, str(e), 429
    path, name = _save_upload(file_storage)
    duration = audio.probe_duration(path)
    if duration is None or not audio.has_audio_stream(path):
        os.unlink(path)
        return None, "No pudimos leer ese archivo como audio. Prueba con otro formato (m4a, mp3, wav…).", 400
    try:
        usage_id = access.check_and_reserve(entry, duration, "transcripcion")
    except access.LimitReached as e:
        os.unlink(path)
        return None, str(e), 429
    job_id = uuid.uuid4().hex
    store.create_job(job_id, entry["label"], "audio", name, params, tmp_path=path)
    store.update_job(job_id, seconds=duration, usage_id=usage_id)
    worker.notify()
    return job_id, None, 200


def _params_from_form():
    return {
        "language": request.form.get("language", "spanish"),
        "speaker_labels": request.form.get("speaker_labels", "false") == "true",
        "names": (request.form.get("names") or "")[:glossary.MAX_NAMES_CHARS],
    }


@app.route("/api/transcribe", methods=["POST"])
@require_access
def transcribe():
    if not lemonfox.api_key():
        return jsonify({"error": "El servicio de transcripción no está configurado en el servidor."}), 503
    f = request.files.get("file")
    if not f:
        return jsonify({"error": "No se recibió archivo de audio."}), 400
    job_id, err, code = enqueue_file(g.access, f, _params_from_form())
    if err:
        return jsonify({"error": err, "limit": code == 429}), code
    return jsonify({"job_id": job_id})


def job_payload(job):
    data = {
        "status": job["status"] if job["status"] in ("done", "error", "expired") else "processing",
        "stage": job.get("stage") or "queued",
        "part": job.get("part") or 0,
        "parts": job.get("parts") or 0,
        "text": job.get("text"),
        "error": job.get("error"),
        "kind": job.get("kind"),
        "filename": job.get("filename"),
        "seconds": job.get("seconds") or 0,
        "note": job.get("note"),
    }
    if job["status"] == "queued":
        data["stage"] = "queued"
        data["queue_position"] = store.queue_position(job["id"])
    if job["status"] == "expired":
        data["error"] = "Este texto ya se borró del servidor. Revisa tu historial en este dispositivo."
    return data


@app.route("/api/job/<job_id>", methods=["GET"])
@require_access
def get_job(job_id):
    job = store.get_job(job_id)
    if not job or job["code_label"] != g.access["label"]:
        return jsonify({"error": "Trabajo no encontrado."}), 404
    return jsonify(job_payload(job))


@app.route("/api/transcribe-url", methods=["POST"])
@require_access
def transcribe_url():
    """Enlace de YouTube: pasa por la misma cola, preparación y acceso que los archivos."""
    if not lemonfox.api_key():
        return jsonify({"error": "El servicio de transcripción no está configurado en el servidor."}), 503
    data = request.get_json(silent=True) or {}
    video_id = youtube.extract_video_id(data.get("url"))
    if not video_id:
        return jsonify({"error": "Ese enlace no parece ser de un video de YouTube."}), 400
    try:
        access.check_not_exhausted(g.access)
    except access.LimitReached as e:
        return _limit_response(e)
    params = {
        "video_id": video_id,
        "language": data.get("language", "spanish"),
        "speaker_labels": bool(data.get("speaker_labels")),
        "names": (data.get("names") or "")[:glossary.MAX_NAMES_CHARS],
    }
    job_id = uuid.uuid4().hex
    store.create_job(job_id, g.access["label"], "youtube", "Video de YouTube", params)
    worker.notify()
    return jsonify({"job_id": job_id})


@app.route("/api/process", methods=["POST"])
@require_access
def process_text():
    if not textproc.available():
        return jsonify({"error": "Esta función no está activada en el servidor."}), 503
    data = request.get_json(silent=True) or {}
    action = data.get("action")
    text = (data.get("text") or "").strip()
    if action not in textproc.ACTIONS:
        return jsonify({"error": "Acción no válida."}), 400
    if not text:
        return jsonify({"error": "No hay texto para procesar."}), 400
    if len(text) > textproc.MAX_INPUT_CHARS:
        return jsonify({"error": "El texto es demasiado largo para procesarlo."}), 400
    try:
        access.check_not_exhausted(g.access)
    except access.LimitReached as e:
        return _limit_response(e)
    job_id = uuid.uuid4().hex
    store.create_job(job_id, g.access["label"], "texto", None, {"action": action, "text": text})
    worker.notify()
    return jsonify({"job_id": job_id})


@app.errorhandler(413)
def too_large(_e):
    return jsonify({"error": "El archivo es demasiado grande (máximo 500 MB)."}), 413


if os.environ.get("TRANSCRIPTOR_NO_WORKER") != "1":
    worker.start()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8000))
    print("\n  Transcriptor Lemonfox — http://localhost:%d\n" % port)
    app.run(host="0.0.0.0", port=port, debug=False, threaded=True)
