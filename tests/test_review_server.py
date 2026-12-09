"""The localhost review page: list, search data, resume view/download, input validation, Quit."""
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

import review_server


@pytest.fixture
def server(packet, monkeypatch):
    monkeypatch.setattr(review_server, "REVIEW", packet["review_dir"])
    monkeypatch.setattr(review_server, "pull", lambda force=False: None)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), review_server.H)
    monkeypatch.setattr(review_server, "_server", [srv])
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    srv.thread = t
    yield f"http://127.0.0.1:{srv.server_address[1]}", packet
    srv.shutdown()


def _get(url):
    with urllib.request.urlopen(url, timeout=10) as r:
        return r.status, dict(r.headers), r.read()


def test_index_lists_jobs(server):
    base, pk = server
    status, _, body = _get(base + "/")
    html = body.decode()
    assert status == 200 and "Acme" in html and f"/open/{pk['pid']}" in html
    assert 'data-fit="77.5"' in html and 'data-ats="88.0"' in html
    assert "View resume" in html and "Download" in html and 'id=q' in html


def test_resume_view_and_download(server):
    base, pk = server
    status, headers, body = _get(f"{base}/resume/{pk['pid']}")
    assert status == 200 and headers["Content-Type"] == "application/pdf" and body.startswith(b"%PDF")
    assert headers["Content-Disposition"].startswith("inline")
    _, headers, _ = _get(f"{base}/resume/{pk['pid']}?download=1")
    assert headers["Content-Disposition"] == 'attachment; filename="Jordan_Example_Resume_Acme.pdf"'


@pytest.mark.parametrize("path", ["/resume/..%2F..%2Fetc", "/resume/UPPER", "/open/..%2Fx", "/nope"])
def test_rejects_bad_paths(server, path):
    base, _ = server
    with pytest.raises(urllib.error.HTTPError) as e:
        _get(base + path)
    assert e.value.code == 404


def _post(url, data, headers=None):
    req = urllib.request.Request(url, data=data.encode(), headers=headers or {}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def test_quit_needs_the_page_token_and_stops_the_server(server):
    base, _ = server
    _, _, body = _get(base + "/")
    assert "⏻ Quit" in body.decode() and review_server.QUIT_TOKEN in body.decode()
    assert _post(base + "/quit", "token=wrong")[0] == 403
    assert _post(base + "/quit", "token=" + review_server.QUIT_TOKEN, {"Origin": "https://evil.example"})[0] == 403
    assert _get(base + "/")[0] == 200            # still running after refused attempts
    status, html = _post(base + "/quit", "token=" + review_server.QUIT_TOKEN)
    assert status == 200 and "Review server stopped" in html
    t = review_server._server[0].thread
    t.join(5)
    assert not t.is_alive(), "server still running after Quit"
