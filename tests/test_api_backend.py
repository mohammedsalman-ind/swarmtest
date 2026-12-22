import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from swarmtest.model import ApiBackend, RateLimitExhausted, TestRequest


class Handler(BaseHTTPRequestHandler):
    """429 for the first ``limit`` requests, then a normal completion."""

    limit = 0
    seen = 0
    retry_after = "0"

    def do_POST(self):  # noqa: N802
        type(self).seen += 1
        if type(self).seen <= type(self).limit:
            self.send_response(429)
            self.send_header("retry-after", type(self).retry_after)
            self.end_headers()
            self.wfile.write(b'{"error": "rate limited"}')
            return
        body = json.dumps({"choices": [{"message": {"content": "```python\nfrom m import f\n\ndef test_f():\n    assert f() == 1\n```"}}]})
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, *args):
        pass


@pytest.fixture
def server():
    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield httpd
    httpd.shutdown()


def request():
    return TestRequest(worktree=None, module="m", function="f", source="def f():\n    return 1\n")


def test_a_429_is_waited_out_and_the_same_request_retried(server, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    Handler.seen = 0
    Handler.limit = 2
    backend = ApiBackend(model="test-model", base_url=f"http://127.0.0.1:{server.server_port}")

    code = backend.write_tests(request())

    assert code.startswith("from m import f")
    assert backend.requests == 3  # two refusals, then the real call
    assert backend.limited == 2
    assert backend.stats()["rate_limited"] == 2


def test_it_gives_up_after_the_waits_are_spent(server, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    Handler.seen = 0
    Handler.limit = 99
    backend = ApiBackend(model="test-model", base_url=f"http://127.0.0.1:{server.server_port}", max_waits=2)

    with pytest.raises(RateLimitExhausted):
        backend.write_tests(request())
    assert backend.limited >= 3


def test_a_missing_key_is_a_clear_error(server, monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    backend = ApiBackend(model="test-model", base_url=f"http://127.0.0.1:{server.server_port}")
    with pytest.raises(RuntimeError, match="GROQ_API_KEY"):
        backend.write_tests(request())
