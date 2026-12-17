# -*- coding: utf-8 -*-
"""
Cola de trabajos en segundo plano.

Los trabajos viven en SQLite (store.py). Un grupo pequeño de hilos los toma de
a uno, de forma justa entre códigos, para que un audio largo de una persona no
deje a las demás esperando. Las rutas HTTP nunca esperan a la transcripción.
"""

import logging
import os
import threading
import time
import traceback

import store

log = logging.getLogger("transcriptor.worker")

_handlers = {}
_wakeup = threading.Condition()
_started = False
_start_lock = threading.Lock()


def handler(kind):
    def deco(fn):
        _handlers[kind] = fn
        return fn
    return deco


def concurrency():
    try:
        return max(1, int(os.environ.get("JOB_CONCURRENCY", "2")))
    except ValueError:
        return 2


def retention_seconds():
    try:
        return max(0.1, float(os.environ.get("TEXT_RETENTION_HOURS", "6"))) * 3600
    except ValueError:
        return 6 * 3600


def notify():
    with _wakeup:
        _wakeup.notify_all()


class Progress:
    """Ayuda a los manejadores a informar la etapa actual."""

    def __init__(self, job_id):
        self.job_id = job_id

    def stage(self, stage, part=0, parts=0):
        store.update_job(self.job_id, stage=stage, part=part, parts=parts)


def _remove_tmp(job):
    p = job.get("tmp_path")
    if p and os.path.exists(p):
        try:
            os.unlink(p)
        except OSError:
            pass


def run_job(job):
    """Ejecuta un trabajo ya marcado como 'processing'."""
    fn = _handlers.get(job["kind"])
    try:
        if fn is None:
            raise RuntimeError("Tipo de trabajo desconocido: %s" % job["kind"])
        fn(job, Progress(job["id"]))
    except UserError as e:
        store.update_job(job["id"], status="error", stage="error", error=str(e))
    except Exception as e:  # error inesperado: se informa sin detalles internos
        log.error("Trabajo %s falló: %s\n%s", job["id"], e, traceback.format_exc())
        store.update_job(job["id"], status="error", stage="error",
                         error="Ocurrió un error inesperado al procesar. Intenta de nuevo.")
    finally:
        _remove_tmp(job)


class UserError(Exception):
    """Error con mensaje apto para mostrar a la persona."""


def _loop():
    while True:
        try:
            job = store.claim_next_job()
        except Exception as e:
            log.error("No se pudo leer la cola: %s", e)
            job = None
        if job is None:
            with _wakeup:
                _wakeup.wait(timeout=5)
            continue
        run_job(job)


def _maintenance():
    while True:
        try:
            store.expire_texts(retention_seconds())
            _sweep_tmp()
        except Exception as e:
            log.error("Mantención falló: %s", e)
        time.sleep(600)


def _sweep_tmp():
    """Borra audios temporales huérfanos (más de 1 día) por si algo quedó atrás."""
    cutoff = time.time() - 86400
    for p in store.tmp_dir().iterdir():
        try:
            if p.is_file() and p.stat().st_mtime < cutoff:
                p.unlink()
        except OSError:
            pass


def recover_after_restart():
    """Los audios no se conservan: lo que quedó a medias se marca para volver a subir."""
    for job in store.interrupted_jobs():
        _remove_tmp(job)
        if job.get("usage_id"):
            store.delete_usage(job["usage_id"])
        store.update_job(job["id"], status="error", stage="error",
                         error="El servidor se reinició mientras se procesaba. Vuelve a subir el audio.")
    for p in store.tmp_dir().iterdir():
        try:
            p.unlink()
        except OSError:
            pass


def start():
    """Arranca los hilos de la cola (una vez por proceso)."""
    global _started
    with _start_lock:
        if _started:
            return
        _started = True
        recover_after_restart()
        for i in range(concurrency()):
            threading.Thread(target=_loop, name="job-%d" % i, daemon=True).start()
        threading.Thread(target=_maintenance, name="maintenance", daemon=True).start()
