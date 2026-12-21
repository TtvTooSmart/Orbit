"""Orbit's loopback-only, streaming Ollama client."""

import http.client
import json
import re
import select
import socket
import time
from contextlib import contextmanager


class Cancelled(RuntimeError):
    """The user stopped this request."""


class RuntimeFailure(RuntimeError):
    """A runtime error safe for the UI."""


def _local_tag(name: str) -> str:
    if (
        not isinstance(name, str)
        or len(name) > 256
        or not re.fullmatch(r"[\w][\w.-]*(?:/[\w][\w.-]*)*(?::[\w][\w.-]*)?", name, re.ASCII)
    ):
        raise ValueError("Select a valid local Ollama model.")
    if name.lower().partition(":")[0].endswith("-cloud") or name.lower().endswith(("-cloud", ":cloud")):
        raise ValueError("Cloud models are disabled.")
    return name if ":" in name else name + ":latest"


def _check(cancel):
    if cancel is not None and cancel.is_set():
        raise Cancelled("Generation stopped.")


def _json_body(body):
    # Keep multilingual histories in native UTF-8 over the loopback connection.
    return json.dumps(body, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode(
        "utf-8", errors="backslashreplace"
    )


def _decode(raw: bytes) -> dict:
    try:
        frame = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise RuntimeFailure("Invalid JSON reply from Ollama.") from exc
    if not isinstance(frame, dict):
        raise RuntimeFailure("Invalid response object from Ollama.")
    if frame.get("error"):
        raise RuntimeFailure("Ollama reported an error. Check the selected local model.")
    return frame


def _token_count(value) -> int:
    return value if type(value) is int and 0 < value <= 1_048_576 else 0


class _Answer:
    """Filter inline thinking tags, including tags split over stream frames."""

    def __init__(self, emit):
        self.emit = emit
        self.hidden = False
        self.pending = ""
        self.chunks = []
        self.length = 0

    def feed(self, text: str, final=False):
        # Most deltas cannot start a tag. Send them immediately, while still
        # suppressing hidden text and checking a previous partial tag below.
        if not self.pending and isinstance(text, str) and "<" not in text:
            self._write(text)
            return
        self.pending += text
        while self.pending:
            marker = "</think>" if self.hidden else "<think>"
            index = self.pending.find(marker)
            if index >= 0:
                self._write(self.pending[:index])
                self.pending = self.pending[index + len(marker) :]
                self.hidden = not self.hidden
            else:
                n = 0 if final else min(len(self.pending), len(marker) - 1)
                while n and not self.pending.endswith(marker[:n]):
                    n -= 1
                self._write(self.pending[: len(self.pending) - n])
                self.pending = self.pending[len(self.pending) - n :]
                return

    def _write(self, text):
        if text and not self.hidden:
            self.length += len(text)
            if self.length > 65536:
                raise RuntimeFailure("The reply exceeded the text limit.")
            self.chunks.append(text)
            self.emit(text)


class _CancellableSocket(socket.socket):
    """Poll while receiving headers and chunks, without timing out a buffered reader.

    On Windows, closing the socket from another thread can leave a read blocked
    until the server sends more bytes, so cancellation belongs in the read loop.
    """

    def __init__(self, cancel):
        super().__init__(socket.AF_INET, socket.SOCK_STREAM)
        # We inject the socket into HTTPConnection and bypass its TCP_NODELAY
        # setup. Small prompt bodies should not wait for a header acknowledgment.
        self.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.cancel = cancel

    def _wait(self, reading):
        inputs, outputs = ([self], []) if reading else ([], [self])
        deadline = time.monotonic() + self.gettimeout()
        while True:
            _check(self.cancel)
            if any(select.select(inputs, outputs, [self], 0.05)):
                return
            if time.monotonic() >= deadline:
                raise TimeoutError

    def recv_into(self, *args, **kwargs):
        self._wait(True)
        return super().recv_into(*args, **kwargs)

    def sendall(self, data, flags=0):
        view = memoryview(data)
        while view:
            self._wait(False)
            count = super().send(view, flags)
            if not count:
                raise ConnectionError("Local socket closed.")
            view = view[count:]


class Ollama:
    def __init__(self, port=11434):
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("Invalid Ollama port.")
        self.port = port

    @contextmanager
    def _response(self, path, body=None, *, cancel=None):
        """One direct HTTP request. Interrupt blocked reads, including before headers."""
        _check(cancel)
        payload = None if body is None else _json_body(body)
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=1.5)
        try:
            connection.sock = _CancellableSocket(cancel)
            connection.sock.settimeout(1.5)
            connection.sock.connect(("127.0.0.1", self.port))
            connection.sock.settimeout(2 if body is None else 600)
            _check(cancel)
            connection.request(
                "GET" if body is None else "POST",
                path,
                payload,
                {"Content-Type": "application/json", "Connection": "close"},
            )
            with connection.getresponse() as response:
                _check(cancel)
                if 300 <= response.status < 400:
                    raise RuntimeFailure("Ollama redirected the request. Redirects are disabled.")
                if response.status != 200:
                    raise RuntimeFailure(
                        f"Ollama returned HTTP {response.status}. Check that the model can run."
                    )
                yield response
        except (http.client.HTTPException, OSError, RuntimeFailure) as exc:
            _check(cancel)
            if isinstance(exc, RuntimeFailure):
                raise
            if isinstance(exc, TimeoutError):
                raise RuntimeFailure("Ollama timed out. Check whether the model is still loading.") from exc
            raise RuntimeFailure(
                f"Cannot reach local Ollama on port {self.port}. Start Ollama and check the port."
            ) from exc
        finally:
            connection.close()

    def _json(self, path, *, cancel=None):
        with self._response(path, cancel=cancel) as response:
            raw = response.read(8_388_609)
            _check(cancel)
            if len(raw) > 8_388_608:
                raise RuntimeFailure("Ollama metadata exceeds 8 MiB.")
            return _decode(raw)

    def models(self, cancel=None):
        models = self._json("/api/tags", cancel=cancel).get("models")
        if not isinstance(models, list):
            raise RuntimeFailure("Ollama returned an invalid model list.")
        names = []
        for model in models:
            if not isinstance(model, dict) or model.get("remote_host") or model.get("remote_model"):
                continue
            try:
                tag = _local_tag(model.get("name") or model.get("model"))
            except ValueError:
                continue
            names.append(tag)
        return list(dict.fromkeys(names))

    def _installed(self, model, *, cancel=None):
        # A loopback server may have cloud-backed aliases. Only send prompts to
        # tags advertised as local, using the server's own normalized spelling.
        tag = _local_tag(model)
        for name in self.models(cancel):
            if name.casefold() == tag.casefold():
                return name
        raise RuntimeFailure(f"{tag} is not installed locally in the connected Ollama library.")

    def chat(self, model, messages, cancel, on_text, on_rate):
        _check(cancel)
        body = dict(
            model=self._installed(model, cancel=cancel),
            messages=messages,
            stream=True,
            think=False,
            options={"num_predict": 2048},
        )
        answer = _Answer(on_text)
        start = None
        intervals = 0
        with self._response("/api/chat", body, cancel=cancel) as response:
            while True:
                line = response.readline(4_194_305)
                _check(cancel)
                if not line:
                    raise RuntimeFailure("The Ollama stream ended before the answer was complete.")
                if len(line) > 4_194_304:
                    raise RuntimeFailure("Oversized Ollama stream frame.")
                if not line.strip():
                    continue
                frame = _decode(line)
                message = frame.get("message", {})
                if not isinstance(message, dict) or not isinstance(message.get("content", ""), str):
                    raise RuntimeFailure("Invalid chat reply from Ollama.")
                complete = frame.get("done") is True
                if message.get("content") or message.get("thinking"):
                    now = time.monotonic()
                    if start is None:
                        start = now
                    else:
                        intervals += 1
                        if now - start >= 0.5:
                            on_rate(intervals / (now - start))
                            start, intervals = now, 0
                answer.feed(message.get("content", ""), final=complete)
                _check(cancel)
                if complete:
                    break
        text = "".join(answer.chunks)
        if not text.strip():
            raise RuntimeFailure(
                "The model returned no visible text. Try a shorter question or a different model."
            )
        tokens = _token_count(frame.get("eval_count"))
        duration = frame.get("eval_duration")
        tps = None
        if type(duration) is int and 0 < duration < 10**15 and tokens:
            tps = round(tokens * 1_000_000_000 / duration, 1)
        return dict(text=text, tokens=tokens, tps=tps, limited=frame.get("done_reason") == "length")
