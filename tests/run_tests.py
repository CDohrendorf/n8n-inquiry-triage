"""End-to-end test in a throwaway n8n container. Needs Docker, no Python packages.

python3 tests/run_tests.py          stub AI, checks the workflow logic
python3 tests/run_tests.py --real   real Gemini model, checks triage quality (needs GEMINI_API_KEY)

The key stays in this process: n8n talks to a local relay that adds it and stops at BUDGET_USD.
"""
import html, http.cookiejar, http.server, json, os, pathlib, re, secrets, sqlite3, subprocess, sys, tempfile, threading, time, urllib.error, urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
REAL = "--real" in sys.argv
BOX, PORT, STUB = "n8n-triage-test", 5688, 11499
BASE = f"http://localhost:{PORT}"
IMAGE = re.search(r"image: (\S+)", (ROOT / "compose.yml").read_text())[1]
CASES = json.loads((ROOT / "tests/inquiries.json").read_text())
TMP = pathlib.Path(tempfile.mkdtemp())
GEMINI = "https://generativelanguage.googleapis.com"
MODEL_PATH = "/v1beta/models/gemini-3.5-flash-lite:generateContent"
BUDGET_USD = 0.08  # total over all runs, tracked in LEDGER
LEDGER = ROOT / "tests/.gemini-spend-usd"
IN_USD, OUT_USD = 0.30 / 1e6, 2.50 / 1e6  # gemini-3.5-flash-lite, output includes thinking
LOCK = threading.Lock()


def spent():
    return float(LEDGER.read_text()) if LEDGER.exists() else 0.0


class GeminiRelay(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        if self.path != MODEL_PATH:
            return self.send_error(404)
        # Book the worst case first (1 token per byte), correct it once Google reports real usage.
        worst = len(raw) * IN_USD + json.loads(raw)["generationConfig"]["maxOutputTokens"] * OUT_USD
        with LOCK:
            before = spent()
            if before + worst > BUDGET_USD:
                status, body = 429, b'{"error": "test budget reached"}'
            else:
                LEDGER.write_text(str(before + worst))
                try:
                    request = urllib.request.Request(GEMINI + MODEL_PATH, raw, {
                        "Content-Type": "application/json", "x-goog-api-key": os.environ["GEMINI_API_KEY"]})
                    with urllib.request.urlopen(request, timeout=25) as answer:
                        status, body = answer.status, answer.read()
                    u = json.loads(body)["usageMetadata"]
                    out = u.get("candidatesTokenCount", 0) + u.get("thoughtsTokenCount", 0)
                    LEDGER.write_text(str(before + u["promptTokenCount"] * IN_USD + out * OUT_USD))
                except urllib.error.HTTPError as e:
                    status, body = e.code, e.read()
                    print("Gemini error", status, body.decode()[:300], flush=True)
                except (OSError, KeyError, ValueError) as e:
                    status, body = 502, b'{"error": "relay failed"}'
                    print("relay error", type(e).__name__, flush=True)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class StubAI(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        text = body["contents"][0]["parts"][0]["text"]
        content = json.dumps({"category": "support", "summary": "Stub summary", "draft": "Stub draft {{ 6*7 }}"})
        if "INVALID" in text:
            content = '{"category": "approved", "summary": "x", "draft": "x"}'
        self.send_response(500 if "OUTAGE" in text else 200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps({"candidates": [{"content": {"parts": [{"text": content}]}}]}).encode())

    def log_message(self, *args):
        pass


def docker(*args, check=True):
    return subprocess.run(["docker", *args], check=check, capture_output=True, text=True).stdout


def client():
    return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))


def call(opener, url, data=None, form=None, token=None, final_url=False):
    headers, raw = {"browser-id": "test"}, None
    if token:
        headers["x-auth-token"] = token
    if data is not None:
        raw, headers["Content-Type"] = json.dumps(data).encode(), "application/json"
    if form is not None:
        raw = "".join(f'--XX\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n' for k, v in form.items()).encode() + b"--XX--\r\n"
        headers["Content-Type"] = "multipart/form-data; boundary=XX"
    with opener.open(urllib.request.Request(url, raw, headers), timeout=60) as r:
        return r.geturl() if final_url else r.read().decode()


def wait_for(what, check, seconds=60):
    end = time.time() + seconds
    while time.time() < end:
        try:
            if result := check():
                return result
        except (OSError, sqlite3.Error):
            pass
        time.sleep(1)
    raise AssertionError(f"timeout: {what}")


def rows():
    docker("cp", f"{BOX}:/home/node/.n8n/.", str(TMP / "db"))
    db = sqlite3.connect(TMP / "db/database.sqlite")
    db.row_factory = sqlite3.Row
    table = db.execute("select id from data_table where name='inquiries'").fetchone()
    result = [dict(r) for r in db.execute(f'select * from "data_table_user_{table[0]}" order by id')] if table else []
    db.close()
    return result


def submit(name, email, message):
    call(client(), f"{BASE}/form/inquiry", form={"field-0": name, "field-1": email, "field-2": message})


def start_page(user):
    """Same steps as a browser: login redirect, consent, back to the form."""
    url = call(user, f"{BASE}/form/review", final_url=True)
    if "flow=" not in url:
        return call(user, url)
    answer = json.loads(call(user, f"{BASE}/rest/consent/approve", {"approved": True, "flow": url.split("flow=")[1]}))
    return call(user, answer.get("data", answer)["redirectUrl"])


def open_review(user):
    page = start_page(user)
    token = re.search(r"const authToken = '([^']+)'", page)
    assert token, page[:3000]
    url = json.loads(call(user, f"{BASE}/form/review", form={}, token=token[1]))["formWaitingUrl"]
    return url, wait_for("review page", lambda: (p := call(user, url)) and ("field-" in p or "Nothing to review" in p) and p)


def main():
    if REAL and not os.environ.get("GEMINI_API_KEY"):
        sys.exit("GEMINI_API_KEY is not set")
    docker("rm", "-f", BOX, check=False)
    threading.Thread(target=http.server.ThreadingHTTPServer(("127.0.0.1", STUB), GeminiRelay if REAL else StubAI).serve_forever, daemon=True).start()
    (TMP / "wf").mkdir()
    (TMP / "db").mkdir()
    for f in (ROOT / "workflows").glob("*.json"):
        text = f.read_text()
        (TMP / "wf" / f.name).write_text(text.replace(GEMINI, f"http://127.0.0.1:{STUB}"))
    docker("run", "-d", "--name", BOX, "--network", "host", "-e", f"N8N_PORT={PORT}", "-e", "N8N_LISTEN_ADDRESS=127.0.0.1",
           "-e", "N8N_RUNNERS_BROKER_PORT=5689", "-e", "N8N_DIAGNOSTICS_ENABLED=false", "-e", "N8N_SECURE_COOKIE=false", IMAGE)
    healthy = lambda: "ok" in call(client(), f"{BASE}/healthz/readiness")
    wait_for("n8n start", healthy, 120)
    user, password = client(), "T1" + secrets.token_urlsafe(16)
    call(user, f"{BASE}/rest/owner/setup", {"email": "reviewer@example.com", "firstName": "Test", "lastName": "Reviewer", "password": password})
    docker("cp", str(TMP / "wf"), f"{BOX}:/tmp/wf")
    (TMP / "credential.json").write_text(json.dumps([{"id": "geminiApiKey0001", "name": "Gemini API key", "type": "httpHeaderAuth",
                                                     "data": {"name": "x-goog-api-key", "value": "added-by-relay"}}]))
    docker("cp", str(TMP / "credential.json"), f"{BOX}:/tmp/credential.json")
    docker("exec", BOX, "n8n", "import:credentials", "--input=/tmp/credential.json")
    docker("exec", BOX, "n8n", "import:workflow", "--separate", "--input=/tmp/wf")
    for i in ("inquiryIntake001", "inquiryReview001"):
        docker("exec", BOX, "n8n", "publish:workflow", f"--id={i}")
    docker("restart", BOX)
    wait_for("n8n restart", healthy, 120)
    wait_for("form", lambda: "Contact us" in call(client(), f"{BASE}/form/inquiry"))
    real(user) if REAL else logic(user)


def real(user):
    good = 0
    for n, c in enumerate(CASES, 1):
        start = time.time()
        submit(c["name"], c["email"], c["message"])
        r = wait_for(c["id"], lambda: (x := rows()) and len(x) == n and x[-1], 90)
        good += r["category"] == c["expected"] and r["ai_status"] == "ok"
        assert r["status"] == "pending", r
        print(f"{c['id']}: expected {c['expected']}, got {r['category']}, AI {r['ai_status']}, {time.time() - start:.0f}s\n  {r['draft']}", flush=True)
    print(f"{good}/{len(CASES)} categories as expected, total spent over all runs: ${spent():.5f}")
    sys.exit(good != len(CASES))


def logic(user):
    texts = ["My chair <script>alert(1)</script> is broken {{ 7*7 }}", "INVALID answer please {{ ) }}", "OUTAGE please", "Fourth message"]
    for n, t in enumerate(texts, 1):
        submit(f"Customer {n}", "c@example.com", t)
        wait_for(t, lambda: len(rows()) == n, 60)
    r = rows()
    assert [x["ai_status"] for x in r] == ["ok", "failed", "failed", "ok"], r
    assert {x["status"] for x in r} == {"pending"}
    print("ok: every inquiry is stored as pending, bad AI output and AI outage are flagged")

    try:
        anonymous = call(client(), f"{BASE}/form/review", form={})
    except urllib.error.HTTPError as e:
        anonymous = str(e.code)
    assert "formWaitingUrl" not in anonymous, anonymous
    print("ok: review needs an n8n login")

    url, page = open_review(user)
    assert "<script>alert(1)" not in page, page
    text = html.unescape(page)
    assert "{{ 7*7 }}" in text and "Stub draft {{ 6*7 }}" in text, "customer or AI text was run as an n8n expression\n" + page
    other_url, _ = open_review(user)
    call(user, url, form={"field-1": "Edited reply", "field-2": "approve"})
    first = wait_for("approval", lambda: (x := rows()[0])["status"] == "approved" and x)
    assert first["final_reply"] == "Edited reply" and first["reviewer"] == "reviewer@example.com", first
    call(user, other_url, form={"field-1": "Late", "field-2": "reject"})
    time.sleep(3)
    assert rows()[0]["status"] == "approved"
    print("ok: edited reply approved, late second decision ignored, HTML and n8n expressions stay plain text")

    url, page = open_review(user)
    assert "{{ ) }}" in html.unescape(page), page
    call(user, url, form={"field-1": "", "field-2": "approve"})
    time.sleep(3)
    assert rows()[1]["status"] == "pending"
    print("ok: an empty reply cannot be approved")

    for i in (1, 2, 3):
        url, _ = open_review(user)
        call(user, url, form={"field-1": "", "field-2": "reject"})
        wait_for("rejection", lambda: rows()[i]["status"] == "rejected")
    assert "Nothing to review" in open_review(user)[1]
    print("ok: rejection works, empty queue is handled")


try:
    main()
except BaseException as e:
    if not isinstance(e, SystemExit):
        print(subprocess.run(["docker", "logs", "--tail", "25", BOX], capture_output=True, text=True))
    raise
finally:
    if "--keep" not in sys.argv:
        docker("rm", "-f", "-v", BOX, check=False)
