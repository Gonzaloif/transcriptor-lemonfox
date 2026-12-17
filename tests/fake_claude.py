"""
Simulador local de la API de Claude (/v1/messages) para probar sin gastar.

    .venv/bin/python tests/fake_claude.py 8902
    ANTHROPIC_API_KEY=x CLAUDE_API_URL=http://127.0.0.1:8902 ...

Para "ordenar en párrafos" devuelve las mismas palabras con un punto cada ~25
palabras y un párrafo cada ~4 oraciones; para lo demás, un texto de ejemplo.
"""
import os
import sys
import time

from flask import Flask, jsonify, request

app = Flask(__name__)
LOG = []


@app.post("/v1/messages")
def messages():
    body = request.get_json()
    LOG.append({k: body.get(k) for k in ("model", "max_tokens", "thinking", "output_config")})
    system = body.get("system") or ""
    user = body["messages"][0]["content"]
    time.sleep(float(os.environ.get("FAKE_DELAY", "1")))
    if "corrector" in system:
        ws = user.split()
        out, sent = [], 0
        for i, w in enumerate(ws, 1):
            out.append(w)
            if i % 25 == 0:
                out[-1] = out[-1].rstrip(".,") + "."
                sent += 1
                out.append("\n\n" if sent % 4 == 0 else "")
        text = " ".join(out).replace(" \n\n ", "\n\n").replace("  ", " ")
    elif "WhatsApp" in system:
        text = "*Tema de la charla (simulado)*\n• Primer punto\n• Segundo punto\n• Tercer punto\n• Cuarto punto"
    elif "Extrae" in system:
        text = "- Idea simulada del tramo"
    else:
        text = "Título simulado\n\nResumen simulado de la charla.\n\n- Idea uno\n- Idea dos"
    return jsonify({
        "id": "msg_fake", "type": "message", "role": "assistant", "model": body.get("model"),
        "content": [{"type": "text", "text": text}], "stop_reason": "end_turn", "stop_sequence": None,
        "usage": {"input_tokens": len(user) // 4, "output_tokens": len(text) // 4},
    })


@app.get("/_log")
def log():
    return jsonify(LOG[-20:])


if __name__ == "__main__":
    app.run(port=int(sys.argv[1]) if len(sys.argv) > 1 else 8902)
