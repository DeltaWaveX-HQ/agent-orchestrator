"""Runs the real orchestrator in its own process with free stand-in agents."""
import http.server, json, os, re, signal, sqlite3, subprocess, sys, threading, time
from pathlib import Path
import pytest

ROOT = Path(__file__).resolve().parent.parent

class Lab:
    def __init__(self, tmp, **change):
        self.home = tmp / "data"; self.home.mkdir()
        head, *domains = re.split(r"(?m)^(?=\[domains\.)", (ROOT / "config.toml").read_text())
        t = head + "".join(domains[:4])                                                            # four keep the tests quick
        base = dict(runner='"standin"', every_hours=0.0003, review_every_hours=0.002, digest_every_hours=0.001, tick_seconds=0.1)
        t = t.replace("[run]", "[run]\nspeed = 0.01\ntick_seconds = 0.1")
        for k, v in (base | change).items(): t = re.sub(rf"(?m)^{k} = \S+", f"{k} = {v}", t)
        (tmp / "config.toml").write_text(t)
        self.env = os.environ | {"ORCH_HOME": str(self.home), "ORCH_CONFIG": str(tmp / "config.toml"), "PYTHONPATH": str(ROOT)}
        self.p = None
    def cli(self, *a, ok=True):
        r = subprocess.run([sys.executable, "-m", "app", *map(str, a)], env=self.env, capture_output=True, text=True, timeout=30)
        assert (r.returncode == 0) == ok, r.stdout + r.stderr
        return r.stdout + r.stderr
    def serve(self): self.p = subprocess.Popen([sys.executable, "-m", "app", "serve"], env=self.env)
    def kill(self):
        if self.p: self.p.send_signal(signal.SIGKILL); self.p.wait(); self.p = None
    def mode(self, m): (self.home / "standin_mode").write_text(m)
    def q(self, sql, *a):
        c = sqlite3.connect(self.home / "orchestrator.db", timeout=10)
        try: return c.execute(sql, a).fetchall()
        finally: c.close()
    def n(self, sql, *a): return self.q(sql, *a)[0][0]
    def state(self): return json.loads(self.n("select v from settings where k='state'"))
    def wait(self, sql, want=1, seconds=25):
        end = time.time() + seconds
        while time.time() < end:
            if (self.n(sql) or 0) >= want: return
            time.sleep(0.1)
        raise AssertionError(f"never happened: {sql} | {self.q('select text from events')}")

@pytest.fixture
def lab(tmp_path):
    made = []
    def make(**k): made.append(Lab(tmp_path, **k)); return made[-1]
    yield make
    for l in made: l.kill()

DONE = "select count(*) from rounds where status='done'"

def test_full_run(lab):
    l = lab(); l.cli("start", "--days", 12 / 86400); l.serve()
    l.wait("select count(*) from settings where k='state' and v='\"finished\"'", seconds=50)
    assert l.n("select count(distinct domain) from rounds where status='done'") == 4
    assert l.n("select count(*) from records where quote like '%not on the page%'") == 0          # fake quotes dropped
    assert l.n("select count(*) from gaps where status='supported'") > 0
    assert all(json.loads(b)["market"] == "" for (b,) in l.q("select body from gaps"))             # unproven market dropped
    assert l.n("select count(*) from questions where source like 'asked by%'") > 0                 # domains share questions
    assert l.n("select count(*) from questions where source='main'") > 0                           # main agent plans
    assert l.n("select count(*) from notices where key like 'digest-%'") > 0
    assert l.n("select count(*) from notices where key like 'final-%'") == 1
    report = (l.home / "reports/final.md").read_text()
    assert "Proof" in report and "No proven figure found" in report

def test_killed_run_resumes_without_loss_or_repeats(lab):
    l = lab(every_hours=5); l.mode("pause:0.6"); l.cli("start"); l.serve()
    l.wait("select count(*) from rounds where research is not null and summary is null")
    saved = dict(l.q("select id,research from rounds where research is not null")); l.kill()
    time.sleep(1); l.serve()
    l.wait(DONE, 4)
    assert all(l.n("select research from rounds where id=?", k) == v for k, v in saved.items())    # finished stages not redone
    assert l.n("select count(*) from rounds") == 4
    assert l.n("select count(*) from records where kind='round_summary'") == 4
    assert l.n("select count(*)-count(distinct key) from records") == 0
    assert l.n("select count(*) from records") == l.n("select count(*) from records_fts")

def test_stop_ends_running_agents_and_resume_continues(lab):
    l = lab(every_hours=5); l.mode("slow"); l.cli("start"); l.serve()
    l.wait("select count(*) from calls", 2); l.cli("stop")
    l.wait("select count(*) from calls where seconds>0", 2, 5)
    before = l.n("select count(*) from calls"); time.sleep(1)
    assert l.n("select count(*) from calls") == before
    l.mode(""); l.cli("resume"); l.wait(DONE, 4)
    assert l.n("select sum(attempts) from rounds") == 0                                            # stopping is not a failure

def test_never_more_than_two_agents(lab):
    l = lab(every_hours=5); l.mode("slow"); l.cli("start"); l.serve(); l.wait("select count(*) from calls", 2); time.sleep(1.5)
    assert l.n("select count(*) from calls") == 2

def test_daily_cap(lab):
    l = lab(calls_per_day=5); l.cli("start"); l.serve(); l.wait("select count(*) from notices where key like 'cap-%'"); time.sleep(1.5)
    assert l.n("select count(*) from calls") <= 6                                                  # two agents may start together
    assert l.n("select count(*) from rounds where status='failed'") == 0

def test_usage_limit_waits_then_continues(lab):
    l = lab(limit_pause_minutes=0.03, every_hours=5); l.mode("limit"); l.cli("start"); l.serve()
    l.wait("select count(*) from notices where key like 'limit-%'"); l.mode(""); l.wait(DONE, 4)
    assert l.n("select sum(attempts) from rounds") == 0

def test_failures_pause_the_domain_and_alert(lab):
    l = lab(); l.mode("fail"); l.cli("start"); l.serve()
    l.wait("select count(*) from notices where priority=5 and title like '%paused'", 4, 40)
    assert l.n("select max(attempts) from rounds") == 2
    l.mode(""); l.cli("resume", "defense"); l.wait("select count(*) from rounds where domain='defense' and status='done'")

def test_timeout(lab):
    l = lab(research=0.01); l.mode("slow"); l.cli("start"); l.serve(); l.wait("select count(*) from events where text like '%took too long%'")

def test_extra_round_now(lab):
    l = lab(every_hours=5, calls_per_day=30); l.cli("start"); l.serve(); l.wait(DONE, 4); time.sleep(2)
    assert l.n("select count(*) from rounds") == 4
    l.cli("round"); l.wait(DONE, 8); time.sleep(2)
    assert l.n("select count(*) from rounds") == 8 and "/50" in l.cli("status").replace(" of ", "/")   # once each, with 20 extra calls

def test_live_screen(lab):
    l = lab(every_hours=5); l.mode("slow"); l.cli("start"); l.serve(); l.wait("select count(*) from calls", 2)
    show = [sys.executable, "-c", "from app.__main__ import screen; print(screen(200))"]
    out = subprocess.run(show, env=l.env, capture_output=True, text=True); assert out.returncode == 0, out.stderr
    assert "Researcher is looking for the answer to" in out.stdout and l.n("select about from calls") in out.stdout
    l.kill(); l.mode(""); l.serve(); l.wait(DONE, 4)
    out = subprocess.run(show, env=l.env, capture_output=True, text=True).stdout
    assert "2 findings" in out and "is looking for" not in out                                     # interrupted calls are not shown as working

def test_domain_added_during_a_run(lab, tmp_path):
    l = lab(every_hours=5); l.cli("start"); l.serve(); l.wait(DONE, 4); l.kill()
    with open(tmp_path / "config.toml", "a") as f: f.write('\n[domains.extra]\nname = "Extra"\nscope = "Extra"\nquestions = ["What is missing in the extra domain?"]\n')
    l.serve(); l.wait("select count(*) from rounds where domain='extra' and status='done'")
    assert l.n("select count(*) from rounds") == 5                                                 # the others were not repeated

def test_only_one_orchestrator(lab):
    l = lab(); l.cli("start"); l.serve(); time.sleep(1); assert "already running" in l.cli("serve", ok=False)

def test_ntfy_sends_once_and_retries(lab):
    got, up = [], [False]
    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            b = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self.send_response(200 if up[0] else 500); self.end_headers()
            if up[0]: got.append(b)
        def log_message(self, *a): pass
    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H); threading.Thread(target=s.serve_forever, daemon=True).start()
    l = lab(every_hours=5, digest_every_hours=5, server=f'"http://127.0.0.1:{s.server_port}"')
    (l.home / "ntfy_topic").write_text("t"); l.cli("start"); l.serve(); time.sleep(1); assert not got
    up[0] = True; l.wait("select count(*) from notices where sent is not null", 5, 30)
    l.wait(DONE, 4); time.sleep(11)                                                                # one more sending pass
    assert len(got) == l.n("select count(*) from notices") and got[0]["title"] == "Research started"
    s.shutdown()

def test_pinecone_saves_searches_and_survives_outage(lab):
    docs, down, made = {}, [False], []
    class H(http.server.BaseHTTPRequestHandler):
        def reply(self, body, code=200):
            self.send_response(code); self.end_headers(); self.wfile.write(json.dumps(body).encode())
        def do_GET(self):
            self.reply({"indexes": []} if self.path == "/indexes" else {"host": f"http://127.0.0.1:{s.server_port}", "status": {"ready": True}})
        def do_POST(self):
            b = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path == "/indexes": made.append(b); return self.reply({}, 201)
            if down[0]: return self.reply({}, 503)
            space = docs.setdefault(self.path.split("/")[2], {})
            if self.path.endswith("upsert"): space.update({d["_id"]: d for d in b["documents"]}); return self.reply({})
            self.reply({"matches": [{"_id": k, "_score": 0.9} for k in list(space)[:b["top_k"]]]})
        def log_message(self, *a): pass
    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H); threading.Thread(target=s.serve_forever, daemon=True).start()
    l = lab(every_hours=5, api=f'"http://127.0.0.1:{s.server_port}"'); (l.home / "pinecone_write_key").write_text("test")
    assert "Connected" in l.cli("pinecone") and made[0]["schema"]["fields"]["text"]["embed"]
    down[0] = True; l.cli("start"); l.serve(); l.wait(DONE, 4)
    l.wait("select count(*) from notices where key like 'pinecone-%'")                             # outage reported, research continued
    assert l.n("select count(*) from records where synced is not null") == 0
    down[0] = False; l.wait("select count(*)=0 from records where synced is null", 1, 30)
    assert sum(map(len, docs.values())) == l.n("select count(*) from records") and len(docs) == 4
    r = subprocess.run([sys.executable, "-c", "from app import store; print(len(store.search('operators lose time', 'defense')))"], env=l.env, capture_output=True, text=True)
    assert int(r.stdout) > 0, r.stderr
    s.shutdown()

@pytest.mark.parametrize("url", ["http://127.0.0.1/", "http://169.254.169.254/opc/v2/instance/", "http://[::1]/", "http://10.0.0.1/",
    "http://localhost/", "http://[::ffff:127.0.0.1]/", "file:///etc/passwd", "https://example.com:8080/", "http://2130706433/", "http://a@example.com/"])
def test_private_addresses_refused(url):
    from app import web
    with pytest.raises(web.PageError): web.read(url)

def test_page_text_skips_scripts():
    from app import web
    assert web.to_text("<html><body><p>Hello <b>big</b> world</p><script>bad()</script><p>Next</p></body></html>") == "Hello big world\nNext"

def test_quote_and_site_checks():
    from app import orchestrator as o
    assert o.plain("It’s  “big”\n—") == o.plain("It's \"big\" -")
    assert o.site("https://www.a.co.uk/x") == "a.co.uk" and o.site("https://b.a.com") == "a.com"

def test_real_agent_is_locked_down():
    from app import agents
    cmd = agents.command("research", "healthcare", "x-1")
    assert cmd[cmd.index("--tools") + 1] == "WebSearch" and "--strict-mcp-config" in cmd and "--restricted" in cmd
    assert not re.search("Bash|Write|Edit|bypass", " ".join(cmd[cmd.index("--tools"):]))
    assert agents.command("database", "", "")[-1] == ""                                            # no tools at all
