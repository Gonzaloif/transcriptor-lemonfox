# -*- coding: utf-8 -*-
"""
Código de acceso y topes mensuales de horas.

ACCESS_CODES: lista separada por comas, punto y coma o saltos de línea.
Cada elemento es  etiqueta:código  o  etiqueta:código:horas
(las horas, si van, reemplazan el tope por código para esa etiqueta).
Ejemplo:  Dirección Nacional:alianza-2027:40, Rama Madres:santuario-77

Si ACCESS_CODES no está definida, la app queda abierta (etiqueta "abierto").
"""

import hmac
import os
import re
import threading
import time

import store

OPEN_LABEL = "abierto"

_reserve_lock = threading.Lock()


class LimitReached(Exception):
    """Se alcanzó un tope mensual. El mensaje es apto para mostrar."""


def parse_codes(raw=None):
    raw = os.environ.get("ACCESS_CODES", "") if raw is None else raw
    codes = []
    for item in re.split(r"[,;\n]+", raw or ""):
        item = item.strip()
        if not item:
            continue
        parts = [p.strip() for p in item.split(":")]
        if len(parts) == 1:
            label, code, hours = parts[0], parts[0], None
        else:
            label, code = parts[0], parts[1]
            hours = None
            if len(parts) >= 3 and parts[2]:
                try:
                    hours = float(parts[2].replace(",", "."))
                except ValueError:
                    hours = None
        if code:
            codes.append({"label": label or code, "code": code, "hours": hours})
    return codes


def access_required():
    return bool(parse_codes())


def resolve(code):
    """Devuelve la entrada del código (dict) o None. Si no hay códigos, entrada abierta."""
    codes = parse_codes()
    if not codes:
        return {"label": OPEN_LABEL, "code": "", "hours": None}
    code = (code or "").strip()
    if not code:
        return None
    found = None
    for entry in codes:
        # compare_digest en todos para no filtrar por tiempo cuál coincidió
        if hmac.compare_digest(entry["code"].encode("utf-8"), code.encode("utf-8")):
            found = entry
    return found


def entry_for_label(label):
    """Entrada del código según su etiqueta (para trabajos ya encolados)."""
    for entry in parse_codes():
        if entry["label"] == label:
            return entry
    return {"label": label, "code": "", "hours": None}


def _env_hours(name):
    v = os.environ.get(name, "").strip()
    if not v:
        return None
    try:
        h = float(v.replace(",", "."))
    except ValueError:
        return None
    return h if h > 0 else None


def limit_hours_for(entry):
    """Tope mensual (horas) para el código, o None si no hay tope."""
    if entry is None or entry["label"] == OPEN_LABEL:
        return None
    if entry.get("hours"):
        return entry["hours"]
    return _env_hours("MONTHLY_HOURS_PER_CODE")


def global_limit_hours():
    return _env_hours("MONTHLY_HOURS_GLOBAL")


def usage_summary(entry):
    used = store.used_seconds(code_label=entry["label"]) / 3600.0
    lim = limit_hours_for(entry)
    g_used = store.used_seconds() / 3600.0
    g_lim = global_limit_hours()
    return {
        "label": entry["label"],
        "used_hours": round(used, 2),
        "limit_hours": lim,
        "global_used_hours": round(g_used, 2),
        "global_limit_hours": g_lim,
    }


def _fmt_h(h):
    if h < 1:
        return "%d minutos" % round(h * 60)
    return ("%.1f horas" % h).replace(".", ",")


def check_and_reserve(entry, seconds, kind):
    """
    Verifica topes y, si hay espacio, registra el consumo (reserva).
    Devuelve el id del registro de consumo. Lanza LimitReached si no cabe.
    """
    seconds = max(0.0, float(seconds or 0))
    with _reserve_lock:
        g_lim = global_limit_hours()
        if g_lim is not None:
            g_used = store.used_seconds() / 3600.0
            if g_used + seconds / 3600.0 > g_lim + 1e-9:
                if g_used >= g_lim:
                    raise LimitReached(
                        "Se alcanzó el tope mensual del servicio (%s). Se renueva el primer día del próximo mes."
                        % _fmt_h(g_lim))
                raise LimitReached(
                    "Este audio supera lo que queda del tope mensual del servicio (quedan %s)."
                    % _fmt_h(g_lim - g_used))
        lim = limit_hours_for(entry)
        if lim is not None:
            used = store.used_seconds(code_label=entry["label"]) / 3600.0
            if used + seconds / 3600.0 > lim + 1e-9:
                if used >= lim:
                    raise LimitReached(
                        "Tu código ya usó su tope de %s este mes. Se renueva el primer día del próximo mes."
                        % _fmt_h(lim))
                raise LimitReached(
                    "Este audio supera lo que le queda a tu código este mes (quedan %s de %s)."
                    % (_fmt_h(lim - used), _fmt_h(lim)))
        return store.add_usage(entry["label"], seconds, kind)


def check_not_exhausted(entry):
    """Rechaza de entrada si el código o el servicio ya están en su tope."""
    with _reserve_lock:
        g_lim = global_limit_hours()
        if g_lim is not None and store.used_seconds() / 3600.0 >= g_lim:
            raise LimitReached(
                "Se alcanzó el tope mensual del servicio (%s). Se renueva el primer día del próximo mes."
                % _fmt_h(g_lim))
        lim = limit_hours_for(entry)
        if lim is not None and store.used_seconds(code_label=entry["label"]) / 3600.0 >= lim:
            raise LimitReached(
                "Tu código ya usó su tope de %s este mes. Se renueva el primer día del próximo mes."
                % _fmt_h(lim))


# ── Freno simple a intentos de adivinar códigos ──

_fail_lock = threading.Lock()
_fails = {}


def too_many_failures(ip):
    now = time.time()
    with _fail_lock:
        hits = [t for t in _fails.get(ip, []) if now - t < 600]
        _fails[ip] = hits
        return len(hits) >= 20


def record_failure(ip):
    with _fail_lock:
        _fails.setdefault(ip, []).append(time.time())
