# -*- coding: utf-8 -*-
"""
Audio de YouTube por dentro.

Orden de intento:
  1. yt-dlp (metadatos, subtítulos y descarga del audio).
  2. Si yt-dlp falla (YouTube suele bloquear servidores en la nube), RapidAPI
     con RAPIDAPI_KEY, como antes.
  3. Si ambas fallan, un mensaje honesto con la alternativa manual.

Subtítulos: si el video tiene subtítulos subidos por su autor en el idioma
elegido, se usan como vía rápida (sin costo de Lemonfox). Nunca se usan los
subtítulos automáticos de YouTube: su calidad es menor que la de Whisper.
"""

import glob
import logging
import os
import re
import time
import uuid
from urllib.parse import parse_qs, urlparse

import requests

import store

log = logging.getLogger("transcriptor.youtube")

HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be", "www.youtu.be"}
ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")

LANG_CODES = {
    "spanish": ["es", "es-419", "es-CL", "es-ES", "es-MX", "es-US"],
    "english": ["en", "en-US", "en-GB"],
    "portuguese": ["pt", "pt-BR", "pt-PT"],
    "french": ["fr", "fr-FR"],
    "german": ["de", "de-DE"],
    "italian": ["it", "it-IT"],
}

MANUAL_FALLBACK = (
    "YouTube no permitió descargar este video desde el servidor. Alternativa: descarga el audio en tu "
    "dispositivo (por ejemplo con ezrip.net u otra herramienta similar) y súbelo en «Archivo de audio»."
)


class YoutubeError(Exception):
    pass


def extract_video_id(url):
    """Devuelve el id de 11 caracteres si la URL es de YouTube; si no, None."""
    url = (url or "").strip()
    if not url:
        return None
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    try:
        u = urlparse(url)
    except ValueError:
        return None
    host = (u.hostname or "").lower()
    if host not in HOSTS:
        return None
    vid = None
    if host.endswith("youtu.be"):
        vid = u.path.strip("/").split("/")[0]
    elif u.path == "/watch":
        vid = (parse_qs(u.query).get("v") or [None])[0]
    else:
        m = re.match(r"^/(?:shorts|live|embed|v)/([^/?#]+)", u.path)
        vid = m.group(1) if m else None
    return vid if vid and ID_RE.match(vid) else None


def canonical_url(video_id):
    return "https://www.youtube.com/watch?v=" + video_id


def ytdlp_enabled():
    return os.environ.get("YOUTUBE_YTDLP", "1") != "0"


def subtitles_enabled():
    return os.environ.get("YOUTUBE_USE_SUBTITLES", "1") != "0"


def rapidapi_key():
    return os.environ.get("RAPIDAPI_KEY", "").strip()


def available():
    return ytdlp_enabled() or bool(rapidapi_key())


def _ydl_opts(**extra):
    opts = {"quiet": True, "no_warnings": True, "noplaylist": True, "socket_timeout": 30,
            "retries": 2, "noprogress": True}
    opts.update(extra)
    return opts


def fetch_info(video_id):
    """Metadatos con yt-dlp: título, duración y subtítulos disponibles."""
    import yt_dlp
    try:
        with yt_dlp.YoutubeDL(_ydl_opts(skip_download=True)) as ydl:
            info = ydl.extract_info(canonical_url(video_id), download=False)
    except Exception as e:
        raise YoutubeError(str(e)[:300])
    if info.get("is_live"):
        raise YoutubeError("live")
    return info


def pick_subtitle_lang(info, language):
    """Idioma de subtítulos manuales que corresponde al idioma pedido, o None."""
    subs = info.get("subtitles") or {}
    for code in LANG_CODES.get(language or "", []):
        if code in subs:
            return code
    base = {c.split("-")[0] for c in LANG_CODES.get(language or "", [])}
    for code in subs:
        if code.split("-")[0] in base and code != "live_chat":
            return code
    return None


def vtt_to_text(vtt):
    """Convierte WebVTT a texto corrido, sin tiempos, etiquetas ni líneas repetidas."""
    lines, prev = [], None
    for raw in vtt.splitlines():
        line = raw.strip()
        if (not line or line == "WEBVTT" or "-->" in line or line.isdigit()
                or line.startswith(("Kind:", "Language:", "NOTE", "STYLE", "REGION"))):
            continue
        line = re.sub(r"<[^>]+>", "", line)
        line = re.sub(r"&nbsp;", " ", line).replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
        line = re.sub(r"\s+", " ", line).strip()
        if line and line != prev:
            lines.append(line)
            prev = line
    return " ".join(lines).strip()


def download_subtitles(video_id, lang):
    import yt_dlp
    base = str(store.tmp_dir() / ("sub_" + uuid.uuid4().hex))
    opts = _ydl_opts(skip_download=True, writesubtitles=True, writeautomaticsub=False,
                     subtitleslangs=[lang], subtitlesformat="vtt", outtmpl=base + ".%(ext)s")
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.download([canonical_url(video_id)])
        files = glob.glob(base + "*.vtt")
        if not files:
            return None
        with open(files[0], encoding="utf-8", errors="replace") as f:
            return vtt_to_text(f.read()) or None
    except Exception as e:
        log.warning("Subtítulos no disponibles: %s", e)
        return None
    finally:
        for p in glob.glob(base + "*"):
            try:
                os.unlink(p)
            except OSError:
                pass


def download_audio_ytdlp(video_id):
    import yt_dlp
    base = str(store.tmp_dir() / ("yt_" + uuid.uuid4().hex))
    opts = _ydl_opts(format="bestaudio/best", outtmpl=base + ".%(ext)s")
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.download([canonical_url(video_id)])
    except Exception as e:
        for p in glob.glob(base + "*"):
            os.unlink(p)
        raise YoutubeError(str(e)[:300])
    files = [p for p in glob.glob(base + ".*") if not p.endswith(".part")]
    if not files:
        raise YoutubeError("yt-dlp no entregó archivo")
    return files[0]


# ── Respaldo: RapidAPI (vía existente) ──

def _fetch_file(link):
    resp = requests.get(link, timeout=300, stream=True, allow_redirects=True,
                        headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"})
    if resp.status_code != 200:
        raise YoutubeError("descarga HTTP %d" % resp.status_code)
    path = str(store.tmp_dir() / ("yt_%s.mp3" % uuid.uuid4().hex))
    with open(path, "wb") as f:
        for chunk in resp.iter_content(chunk_size=65536):
            f.write(chunk)
    if os.path.getsize(path) < 1000:
        os.unlink(path)
        raise YoutubeError("archivo descargado muy pequeño")
    return path


def download_audio_rapidapi(video_id):
    """Devuelve (ruta, título). Lanza YoutubeError si no se pudo."""
    key = rapidapi_key()
    if not key:
        raise YoutubeError("sin RAPIDAPI_KEY")
    yt_url = canonical_url(video_id)
    try:
        r = requests.get("https://youtube-to-mp315.p.rapidapi.com/download",
                         params={"url": yt_url, "format": "mp3"},
                         headers={"x-rapidapi-key": key, "x-rapidapi-host": "youtube-to-mp315.p.rapidapi.com"},
                         timeout=120)
        if r.status_code == 200:
            d = r.json()
            link = d.get("url") or d.get("link") or d.get("downloadUrl") or ""
            if link:
                return _fetch_file(link), d.get("title")
    except Exception as e:
        log.warning("RapidAPI (mp315) falló: %s", e)
    try:
        headers = {"x-rapidapi-key": key, "x-rapidapi-host": "youtube-mp36.p.rapidapi.com"}
        d, polls = {}, 0
        while polls < 9:
            r = requests.get("https://youtube-mp36.p.rapidapi.com/dl", params={"id": video_id},
                             headers=headers, timeout=60)
            if r.status_code != 200:
                break
            d = r.json()
            if d.get("status") not in ("processing", "in process"):
                break
            polls += 1
            time.sleep(8)
        if d.get("status") == "ok" and d.get("link"):
            return _fetch_file(d["link"]), d.get("title")
    except Exception as e:
        log.warning("RapidAPI (mp36) falló: %s", e)
    raise YoutubeError("RapidAPI no entregó el audio")


def safe_title(title):
    t = re.sub(r"[^\w\s.,()¿?¡!-]", "", title or "", flags=re.UNICODE).strip()
    return (t or "Video de YouTube")[:120]

