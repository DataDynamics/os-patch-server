import ast
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from ospatch_agent import inventory, transport

AGENT = Path(inventory.__file__).parent


@pytest.mark.parametrize("path", sorted(set(AGENT.glob("*.py")) - {AGENT / "helper_yum.py"}), ids=lambda p: p.name)
def test_python36_syntax(path):
    ast.parse(path.read_text(encoding="utf-8"), feature_version=(3, 6))


def test_parse_packages():
    text = "bash\t0\t5.1.8\t9.el9\tx86_64\ngpg-pubkey\t0\tabc\tdef\t(none)\nbind\t32\t9.16\t1\tx86_64\n"
    assert inventory.parse_packages(text) == [
        {"name": "bash", "epoch": 0, "version": "5.1.8", "release": "9.el9", "arch": "x86_64"},
        {"name": "bind", "epoch": 32, "version": "9.16", "release": "1", "arch": "x86_64"},
    ]


def test_parse_os_release():
    assert inventory.parse_os_release('# c\nID="rocky"\nVERSION_ID=\'9.4\'\n') == {
        "ID": "rocky", "VERSION_ID": "9.4"}


def test_repos(tmp_path):
    (tmp_path / "a.repo").write_text(
        "[base]\nname=Base %d\nbaseurl=http://user:pw@repo/$releasever/\n[off]\nenabled=0\n")
    (tmp_path / "bad.repo").write_text("no section\n")
    assert inventory.repos(str(tmp_path)) == [
        {"id": "base", "name": "Base %d", "enabled": True, "url": "http://***@repo/$releasever/"},
        {"id": "off", "name": "", "enabled": False, "url": ""},
    ]


def test_client_sends_token_and_reports_error():
    seen = {}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            seen["auth"] = self.headers["Authorization"]
            seen["body"] = json.loads(self.rfile.read(int(self.headers["Content-Length"])).decode())
            self.send_response(409)
            self.end_headers()
            self.wfile.write(json.dumps({"detail": "중복"}).encode())

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.handle_request, daemon=True).start()
    try:
        client = transport.Client("http://127.0.0.1:%d/" % server.server_port, "tok")
        with pytest.raises(transport.ApiError) as caught:
            client.call("POST", "/x", {"a": 1})
    finally:
        server.server_close()
    assert caught.value.status == 409 and "중복" in str(caught.value)
    assert seen == {"auth": "Bearer tok", "body": {"a": 1}}
