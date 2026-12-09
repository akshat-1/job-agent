"""
Tiny local web server (127.0.0.1 only) behind the e-mail's "Open autofilled form" buttons.

    http://localhost:8765/            all jobs waiting for you
    http://localhost:8765/open/<id>   opens that job in the assisted browser (assist.py), already filled in
    POST /quit                        the page's "Quit" button: closes any assisted browsers it opened and stops the server

Installed as a systemd user service by `./install_local.sh`, so it's always running on this laptop.
It only listens on localhost; it can do nothing except open the browser for a review packet in review/.
"""
import hmac
import html
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
REVIEW = os.path.join(BASE, "review")
PY = sys.executable   # the venv interpreter running this server (works on Linux, macOS, Windows)
PORT = int(os.environ.get("REVIEW_PORT", "8765"))
PID_RE = re.compile(r"^[a-z0-9-]{3,120}$")
_last_pull = [0.0]
_running = {}
# Per-run secret in the page's Quit form, so another website can't POST /quit to this server.
QUIT_TOKEN = secrets.token_urlsafe(24)
_server = [None]


def pull(force=False):
    if force or time.time() - _last_pull[0] > 60:
        _last_pull[0] = time.time()
        subprocess.run(["git", "pull", "--ff-only", "-q"], cwd=BASE, timeout=60,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def packets():
    from assist import done_packets
    done = done_packets()
    out = []
    for pid in os.listdir(REVIEW) if os.path.isdir(REVIEW) else []:
        try:
            with open(os.path.join(REVIEW, pid, "job.json"), encoding="utf-8") as f:
                j = json.load(f)
            with open(os.path.join(REVIEW, pid, "answers.json"), encoding="utf-8") as f:
                a = json.load(f)
            with open(os.path.join(REVIEW, pid, "ats.json"), encoding="utf-8") as f:
                ats = json.load(f)
        except (OSError, ValueError):
            continue
        out.append(dict(pid=pid, job=j, status=a.get("status"), ats=ats.get("total"), done=done.get(pid),
                        unanswered=a.get("unanswered") or []))
    return sorted(out, key=lambda p: (bool(p["done"]), p["job"].get("created") or "", p["job"].get("fit_score") or 0),
                  reverse=False)


PAGE = """<!doctype html><meta charset=utf-8><title>Job agent — review</title>
<style>body{{font:14px system-ui,sans-serif;margin:24px;max-width:1100px}}table{{border-collapse:collapse;width:100%}}
td,th{{padding:6px 8px;border-bottom:1px solid #ddd;text-align:left}}a.b{{background:#1f6feb;color:#fff;padding:5px 10px;
border-radius:5px;text-decoration:none}}a.b.g{{background:#546e7a}}.done{{color:#999}}.msg{{background:#e8f5e9;padding:10px;border-radius:6px}}
.bar{{display:flex;gap:8px;align-items:center;margin:12px 0}}.bar input{{flex:1;padding:7px 10px;font-size:14px;
border:1px solid #bbb;border-radius:6px}}.bar button{{padding:7px 12px;border:1px solid #bbb;border-radius:6px;background:#f6f8fa;
cursor:pointer;font-size:13px}}.bar button.on{{background:#1f6feb;color:#fff;border-color:#1f6feb}}
th.s{{cursor:pointer;user-select:none}}#count{{color:#666;font-size:13px;white-space:nowrap}}
.top{{display:flex;justify-content:space-between;align-items:center}}.top form{{margin:0}}
.quit{{background:#c62828;color:#fff;border:0;border-radius:6px;padding:7px 14px;font-size:13px;cursor:pointer}}</style>
<div class=top><h2>Jobs waiting for you</h2>
<form method=post action=/quit onsubmit="return confirm('Stop the job agent review server?\n\nAny assisted browser windows it opened are closed too (unsaved form input is lost). The e-mail buttons stop working until you start it again.')">
<input type=hidden name=token value="{token}"><button class=quit title="Stop this local server and close its browser windows">⏻ Quit</button></form></div>{msg}
<p>Click <b>Open</b>: a browser window opens with the application filled in. Log in / solve the CAPTCHA / check the
answers and click the site's Submit yourself, then press <b>✅ I submitted it</b> in the agent box.</p>
<div class=bar>
  <input id=q type=search placeholder="Search company, title, location, source, status…" autofocus>
  <button data-k=fit class=on>Sort by Fit ↓</button><button data-k=ats>Sort by ATS ↓</button>
  <label style="font-size:13px;white-space:nowrap"><input type=checkbox id=hd checked> hide submitted</label>
  <span id=count></span>
</div>
<table><thead><tr><th>Job</th><th class=s data-k=fit>Fit</th><th class=s data-k=ats>ATS</th><th>Status</th><th></th></tr></thead>
<tbody id=rows>{rows}</tbody></table>
<script>
const tb=document.getElementById('rows'), q=document.getElementById('q'), hd=document.getElementById('hd');
let key=localStorage.jaSort||'fit', dir=+(localStorage.jaDir||-1);
function apply(){{
  const terms=q.value.toLowerCase().split(/\\s+/).filter(Boolean);
  const rows=[...tb.rows];
  rows.sort((a,b)=>(a.dataset.done-b.dataset.done)||dir*((+a.dataset[key]||0)-(+b.dataset[key]||0)));
  let n=0;
  for(const r of rows){{
    const t=r.dataset.text, show=terms.every(w=>t.includes(w))&&!(hd.checked&&r.dataset.done==='1');
    r.style.display=show?'':'none'; n+=show; tb.appendChild(r);
  }}
  document.getElementById('count').textContent=n+' / '+rows.length+' jobs';
  document.querySelectorAll('.bar button').forEach(b=>{{b.classList.toggle('on',b.dataset.k===key);
    b.textContent='Sort by '+(b.dataset.k==='fit'?'Fit':'ATS')+(b.dataset.k===key?(dir<0?' ↓':' ↑'):'');}});
  localStorage.jaSort=key; localStorage.jaDir=dir; localStorage.jaQ=q.value;
}}
function sortBy(k){{ if(k===key) dir=-dir; else {{key=k; dir=-1;}} apply(); }}
document.querySelectorAll('[data-k]').forEach(e=>e.onclick=()=>sortBy(e.dataset.k));
q.oninput=apply; hd.onchange=apply; q.value=localStorage.jaQ||''; apply();
</script>"""


def render(msg=""):
    rows = []
    items = packets()
    pending = sorted([p for p in items if not p["done"]], key=lambda p: -(p["job"].get("fit_score") or 0))
    for p in pending + [p for p in items if p["done"]]:
        j = p["job"]
        cls = ' class="done"' if p["done"] else ""
        status = "submitted " + p["done"] if p["done"] else (p["status"] or "")
        if p["unanswered"] and not p["done"]:
            status += f" · {len(p['unanswered'])} question(s) for you"
        text = " ".join(str(x or "") for x in (j.get("company"), j.get("title"), j.get("location"), j.get("source"),
                                               j.get("ats"), status)).lower()
        rows.append(f"<tr{cls} data-fit=\"{j.get('fit_score') or 0}\" data-ats=\"{p['ats'] or 0}\" "
                    f"data-done=\"{1 if p['done'] else 0}\" data-text=\"{html.escape(text)}\">"
                    f"<td><b>{html.escape(j.get('company') or '')}</b> — {html.escape(j.get('title') or '')}"
                    f"<br><small>{html.escape(j.get('location') or '')} · {html.escape(j.get('source') or '')}</small></td>"
                    f"<td>{j.get('fit_score') or ''}</td><td>{p['ats'] or ''}</td><td>{html.escape(status)}</td>"
                    f"<td style=\"white-space:nowrap\"><a class=b href=\"/open/{p['pid']}\">Open</a> "
                    f"<a class=\"b g\" href=\"/resume/{p['pid']}\" target=_blank>View resume</a> "
                    f"<a class=\"b g\" href=\"/resume/{p['pid']}?download=1\">Download</a></td></tr>")
    return PAGE.format(msg=f'<p class=msg>{msg}</p>' if msg else "", rows="".join(rows), token=QUIT_TOKEN)


BYE = """<!doctype html><meta charset=utf-8><title>Job agent — stopped</title>
<body style="font:15px system-ui,sans-serif;margin:40px"><h2>Review server stopped</h2>
<p>{closed}You can close this tab. To start it again run <code>systemctl --user start job-agent-review</code>
(or <code>venv/bin/python review_server.py</code>).</p></body>"""


def stop_assistants():
    """Terminate the assisted-browser processes this server started (each runs in its own process group)."""
    procs = [p for p in _running.values() if p.poll() is None]
    for p in procs:
        _kill_tree(p)
    deadline = time.time() + 5
    for p in procs:
        try:
            p.wait(timeout=max(0.1, deadline - time.time()))
        except subprocess.TimeoutExpired:
            _kill_tree(p, force=True)
    return len(procs)


def _kill_tree(p, force=False):
    """Stop assist.py and the browser it launched."""
    try:
        if os.name == "nt":   # no process groups: taskkill /T takes the whole tree
            subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True)
        else:
            os.killpg(p.pid, signal.SIGKILL if force else signal.SIGTERM)
    except OSError:
        pass


class H(BaseHTTPRequestHandler):
    def _send(self, body, code=200):
        b = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        path = self.path.split("?")[0].rstrip("/")
        if path in ("", "/index.html"):
            pull()
            return self._send(render())
        m = re.match(r"^/resume/(.+)$", path)
        if m:
            return self._resume(m.group(1), download="download=1" in self.path)
        m = re.match(r"^/open/(.+)$", path)
        if not m or not PID_RE.match(m.group(1)):
            return self._send("not found", 404)
        pid = m.group(1)
        if not os.path.isdir(os.path.join(REVIEW, pid)):
            pull(force=True)
        if not os.path.isdir(os.path.join(REVIEW, pid)):
            return self._send(render(f"Packet {html.escape(pid)} isn't here yet — wait for the CI run to push it, "
                                     f"then reload."), 404)
        proc = _running.get(pid)
        if proc and proc.poll() is None:
            return self._send(render("That job is already open in a browser window."))
        logf = open(os.path.join(BASE, "logs", "assist.log"), "a", encoding="utf-8")
        _running[pid] = subprocess.Popen([PY, os.path.join(BASE, "assist.py"), pid], cwd=BASE, stdout=logf,
                                         stderr=subprocess.STDOUT, start_new_session=True)
        return self._send(render("Opening the browser with the form filled in — it takes ~10 s."))

    def do_POST(self):
        if self.path.split("?")[0].rstrip("/") != "/quit":
            return self._send("not found", 404)
        origin = self.headers.get("Origin")
        if origin and origin not in (f"http://localhost:{PORT}", f"http://127.0.0.1:{PORT}"):
            return self._send("forbidden", 403)
        n = min(int(self.headers.get("Content-Length") or 0), 4096)
        token = (parse_qs(self.rfile.read(n).decode(errors="replace")).get("token") or [""])[0]
        if not hmac.compare_digest(token, QUIT_TOKEN):
            return self._send(render("Quit refused: this page is out of date. Reload it and press Quit again."), 403)
        n = stop_assistants()
        self._send(BYE.format(closed=f"Closed {n} assisted browser window(s). " if n else ""))
        print("quit requested from the review page — stopping", flush=True)
        threading.Thread(target=_server[0].shutdown, daemon=True).start()

    def _resume(self, pid, download=False):
        """The tailored resume PDF of one packet: inline (view in the browser) or as a download."""
        if not PID_RE.match(pid):
            return self._send("not found", 404)
        try:
            with open(os.path.join(REVIEW, pid, "job.json"), encoding="utf-8") as f:
                j = json.load(f)
            with open(os.path.join(REVIEW, pid, os.path.basename(j["pdf"])), "rb") as f:
                data = f.read()
        except (OSError, ValueError, KeyError):
            return self._send("resume not found", 404)
        company = re.sub(r"[^A-Za-z0-9]+", "_", j.get("company") or "").strip("_")[:30]
        name = os.path.splitext(os.path.basename(j["pdf"]))[0] + (f"_{company}" if company else "") + ".pdf"
        self.send_response(200)
        self.send_header("Content-Type", "application/pdf")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Disposition", f'{"attachment" if download else "inline"}; filename="{name}"')
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    os.makedirs(os.path.join(BASE, "logs"), exist_ok=True)
    print(f"review server on http://localhost:{PORT}", flush=True)
    _server[0] = ThreadingHTTPServer(("127.0.0.1", PORT), H)
    try:
        _server[0].serve_forever()
    finally:
        _server[0].server_close()
    # Exit code 0: systemd (Restart=on-failure) leaves the service stopped instead of restarting it.
    sys.exit(0)
