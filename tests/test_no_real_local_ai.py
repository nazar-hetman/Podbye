"""The test run never reaches an AI server running on the developer's machine.

conftest._no_real_local_ai_server refuses loopback connections to the ports
in LOCAL_CANDIDATE_ENDPOINTS. These tests pin what it refuses and what it
leaves alone: a server a test starts on an OS-assigned port still works.
"""
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import pytest

from app.services import ollama_client as oc


@pytest.mark.parametrize("endpoint", oc.LOCAL_CANDIDATE_ENDPOINTS)
def test_every_local_candidate_is_refused(endpoint):
    port = urlsplit(endpoint).port
    for host in ("127.0.0.1", "localhost"):
        with pytest.raises(ConnectionRefusedError):
            socket.create_connection((host, port), timeout=1)
    with socket.socket() as s:
        assert s.connect_ex(("127.0.0.1", port)) != 0
    assert oc._port_is_open(endpoint) is False


def test_discovery_finds_no_local_runtime():
    oc.reset_backend_cache()
    try:
        result = oc.probe(oc.LOCAL_ENDPOINT, discover=True)
        assert result["status"] != oc.STATUS_ONLINE
    finally:
        oc.reset_backend_cache()


def test_a_server_the_test_starts_itself_still_answers():
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            body = json.dumps({"models": [{"name": "fixture:1b", "size": 1}]}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    endpoint = "http://127.0.0.1:%d" % server.server_address[1]
    oc.reset_backend_cache()
    try:
        assert oc._port_is_open(endpoint)
        assert oc.detect_backend(endpoint, force_refresh=True) == oc.BACKEND_OLLAMA
    finally:
        server.shutdown()
        server.server_close()
        oc.reset_backend_cache()
