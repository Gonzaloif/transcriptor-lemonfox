"""
Simulador local de Lemonfox para probar sin gastar crédito.

    .venv/bin/python tests/fake_lemonfox.py 8901
    LEMONFOX_URL=http://127.0.0.1:8901/v1/audio/transcriptions LEMONFOX_API_KEY=x ...

Devuelve un texto que dice qué recibió y tarda FAKE_DELAY segundos (por defecto 4).
"""
import os
import subprocess
import sys
import tempfile
import time

from flask import Flask, jsonify, request

app = Flask(__name__)


@app.post("/v1/audio/transcriptions")
def transcribe():
    f = request.files.get("file")
    if not f:
        return jsonify({"error": {"message": "file requerido"}}), 400
    with tempfile.NamedTemporaryFile(suffix=os.path.splitext(f.filename)[1]) as tmp:
        f.save(tmp.name)
        size = os.path.getsize(tmp.name)
        dur = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of",
                              "default=nw=1:nk=1", tmp.name], capture_output=True, text=True).stdout.strip()
    time.sleep(float(os.environ.get("FAKE_DELAY", "4")))
    prompt = request.form.get("prompt", "")
    text = ("[simulado] Recibí %s (%d bytes, %s s, idioma %s). Prompt: %s"
            % (f.filename, size, dur, request.form.get("language"), prompt[:120]))
    if request.form.get("response_format") == "verbose_json":
        return jsonify({"text": text, "segments": [{"speaker": "SPEAKER_00", "text": text}]})
    return text, 200, {"Content-Type": "text/plain; charset=utf-8"}


if __name__ == "__main__":
    app.run(port=int(sys.argv[1]) if len(sys.argv) > 1 else 8901)
