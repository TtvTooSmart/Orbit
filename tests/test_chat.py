"""Quick Chat tests. No model download or running Ollama instance required."""

import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import unittest

from app import Server, Session, messages
from runtime import Cancelled, Ollama, RuntimeFailure


class SampleModel(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path != "/api/tags":
            return self.send_error(404)
        self.send_response(200)
        self.end_headers()
        self.wfile.write(
            json.dumps(
                {
                    "models": [
                        {"name": "sample"},
                        {"name": "remote", "remote_model": "another"},
                        {"name": "remote:cloud"},
                        {"name": "sample:latest"},
                    ]
                }
            ).encode()
        )

    def do_POST(self):
        if self.path != "/api/chat":
            return self.send_error(404)
        self.server.request_data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.send_response(200)
        self.end_headers()
        for part in ["<thi", "nk>internal</th", "ink>Hello", " 🌍"]:
            self.wfile.write(json.dumps({"message": {"content": part}}).encode() + b"\n")
        self.wfile.write(b'{"done":true,"eval_count":20,"eval_duration":500000000}\n')


class QuickChatTest(unittest.TestCase):
    def start(self, server):
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        return server

    def setUp(self):
        self.backend = self.start(ThreadingHTTPServer(("127.0.0.1", 0), SampleModel))
        self.engine = Ollama(self.backend.server_port)
        self.server = self.start(Server(Session(self.engine)))

    def request(self, path, data, **headers):
        connection = http.client.HTTPConnection(self.server.address, timeout=3)
        self.addCleanup(connection.close)
        auth = {
            "X-Desk": self.server.secret,
            "Content-Type": "application/json",
            "Origin": self.server.url,
        }
        connection.request("POST", path, json.dumps(data), {**auth, **headers})
        response = connection.getresponse()
        return response.status, [json.loads(line) for line in response.read().splitlines()]

    def test_stream(self):
        status, events = self.request("/api/run", dict(model="sample", prompt="Hello", runId="one"))
        self.assertEqual(status, 200)
        self.assertEqual(events[0]["type"], "start")
        self.assertEqual("".join(e["text"] for e in events if e["type"] == "delta"), "Hello 🌍")
        self.assertEqual(events[-1]["result"]["tps"], 40)
        self.assertEqual(self.backend.request_data["messages"], [{"role": "user", "content": "Hello"}])

    def test_only_installed_models(self):
        self.assertEqual(self.engine.models(), ["sample:latest"])
        with self.assertRaises(RuntimeFailure):
            self.engine.chat("remote", [], threading.Event(), None, None)
        self.assertFalse(hasattr(self.backend, "request_data"))

    def test_api_requires_same_origin_and_session(self):
        for headers in [{"Origin": "null"}, {"X-Desk": ""}]:
            self.assertEqual(self.request("/api/quick", {}, **headers)[0], 403)

    def test_only_text_turns(self):
        with self.assertRaises(ValueError):
            messages(dict(prompt="Hello", history=[dict(role="system"), dict(role="assistant")]))
        with self.assertRaises(ValueError):
            messages(dict(prompt="   "))

    def test_stop_is_scoped_to_the_active_reply(self):
        events = []
        session = Session(None)

        def emit(event):
            events.append(event)
            session.stop("older")
            if event["type"] == "delta":
                session.stop("current")

        with self.assertRaises(Cancelled):
            session.run(dict(prompt="Hello", runId="current"), emit)
        self.assertEqual([event["type"] for event in events], ["start", "delta"])
        self.assertIsNone(session.active)
