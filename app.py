"""Orbit Quick Chat, the standalone local chat from 1.3.0-beta.11."""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import secrets
import threading

from runtime import Cancelled, Ollama, RuntimeFailure


WEB = Path(__file__).resolve().parent / "web"
ASSETS = {
    "/": ("index.html", "text/html"),
    "/style.css": ("style.css", "text/css"),
    "/mark.svg": ("mark.svg", "image/svg+xml"),
    "/reading.js": ("reading.js", "text/javascript"),
    "/quick.js": ("quick.js", "text/javascript"),
}
LIMIT = 1_048_576


def messages(data):
    """Accept up to three complete turns and one question. Forward only text."""
    prompt, history = data.get("prompt"), data.get("history", [])
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 12000:
        raise ValueError("Write a message with 1 to 12,000 characters.")
    if not isinstance(history, list) or len(history) > 6 or len(history) % 2:
        raise ValueError("Expected up to three complete turns.")
    result = []
    for index, message in enumerate(history):
        role = "assistant" if index % 2 else "user"
        if not isinstance(message, dict) or message.get("role") != role:
            raise ValueError("Previous turns must alternate between user and assistant.")
        text = message.get("content")
        if not isinstance(text, str) or not text.strip() or len(text) > 65536:
            raise ValueError("Invalid turn. Start a new chat.")
        result.append(dict(role=role, content=text))
    return result + [dict(role="user", content=prompt.strip())]


class Session:
    def __init__(self, engine):
        self.engine = engine
        self.lock = threading.Lock()
        self.active = None

    def stop(self, run_id):
        with self.lock:
            if self.active and self.active[0] == run_id:
                self.active[1].set()

    def run(self, data, emit):
        turns = messages(data)
        run_id = data.get("runId")
        if not isinstance(run_id, str) or not re.fullmatch(r"[a-zA-Z0-9-]{1,64}", run_id):
            raise ValueError("Invalid request ID.")
        cancel = threading.Event()
        with self.lock:
            if self.active:
                raise ValueError("A reply is already running in this session.")
            self.active = run_id, cancel
        try:
            emit(dict(type="start"))
            if self.engine is None:
                text = "This is a preview of Orbit. Start Orbit without --preview to chat with a local model."
                for word in text.split(" "):
                    if cancel.wait(0.05):
                        raise Cancelled()
                    emit(dict(type="delta", text=word + " "))
                return dict(text=text, tokens=0, tps=None, limited=False)
            return self.engine.chat(
                data.get("model"),
                turns,
                cancel,
                lambda text: emit(dict(type="delta", text=text)),
                lambda tps: emit(dict(type="speed", tps=round(tps, 1))),
            )
        finally:
            with self.lock:
                self.active = None


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, session, port=0):
        self.state = session
        self.secret = secrets.token_urlsafe(32)
        super().__init__(("127.0.0.1", port), Handler)
        self.address = f"127.0.0.1:{self.server_port}"
        self.url = "http://" + self.address


class Handler(BaseHTTPRequestHandler):
    timeout = 15

    def log_message(self, *args):
        pass

    def begin(self, code, mime, length=None):
        self.send_response(code)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; frame-ancestors 'none'; "
            "object-src 'none'; base-uri 'none'; form-action 'none'",
        )
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if length is not None:
            self.send_header("Content-Length", str(length))
        self.end_headers()

    def reply(self, payload, code=200):
        body = json.dumps(payload, allow_nan=False).encode()
        self.begin(code, "application/json", len(body))
        self.wfile.write(body)

    def do_GET(self):
        asset = ASSETS.get(self.path)
        if not asset or self.headers.get("Host") != self.server.address:
            return self.reply({}, 404)
        body = (WEB / asset[0]).read_bytes()
        self.begin(200, asset[1], len(body))
        self.wfile.write(body)

    def do_POST(self):
        s = self.server
        if (
            self.headers.get("Host") != s.address
            or self.headers.get("Origin") != s.url
            or self.headers.get_content_type() != "application/json"
            or not secrets.compare_digest(self.headers.get("X-Desk", "").encode(), s.secret.encode())
        ):
            return self.reply({"error": "Reopen the Orbit link from your terminal."}, 403)
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if (
                len(self.headers.get_all("Content-Length", [])) != 1
                or not 0 < size <= LIMIT
                or "Transfer-Encoding" in self.headers
            ):
                raise ValueError()
            body = json.loads(self.rfile.read(size))
            if not isinstance(body, dict):
                raise ValueError()
        except (ValueError, RecursionError):
            return self.reply({"error": "Invalid or oversized request."}, 400)
        if self.path == "/api/quick":
            try:
                engine = s.state.engine
                models = engine.models() if engine else ["Preview"]
                return self.reply(dict(models=models, offline=engine is None))
            except RuntimeFailure as exc:
                return self.reply({"error": str(exc)}, 503)
        if self.path == "/api/stop":
            s.state.stop(body.get("runId"))
            return self.reply({})
        if self.path != "/api/run":
            return self.reply({}, 404)
        self.stream(body)

    def stream(self, data):
        self.begin(200, "application/x-ndjson")

        def emit(event):
            self.wfile.write(json.dumps(event, allow_nan=False).encode() + b"\n")
            self.wfile.flush()

        try:
            result = self.server.state.run(data, emit)
            emit(dict(type="done", result=result))
        except Cancelled:
            emit(dict(type="stopped"))
        except (ValueError, RuntimeFailure) as exc:
            emit(dict(type="error", error=str(exc)))
        except (ConnectionError, TimeoutError):
            return


def main():
    parser = argparse.ArgumentParser(description="Orbit local chat")
    parser.add_argument(
        "--preview", action="store_true", help="Use a fixed reply without contacting Ollama"
    )
    args = parser.parse_args()
    with Server(Session(None if args.preview else Ollama())) as server:
        print("Open this link on this computer. Press Ctrl+C to stop Orbit.", flush=True)
        print(server.url + "/#" + server.secret, flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
