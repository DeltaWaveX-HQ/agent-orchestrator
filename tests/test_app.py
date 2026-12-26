"""Runs the real orchestrator in its own process with free stand-in agents."""
import http.client, http.server, json, os, re, signal, socket, sqlite3, subprocess, sys, threading, time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
import pytest

ROOT = Path(__file__).resolve().parent.parent

class Lab:
    def __init__(self, tmp, **change):
        self.home = tmp / "data"; self.home.mkdir()
        head, *domains = re.split(r"(?m)^(?=\[domains\.)", (ROOT / "config.toml").read_text())
        t = head + "".join(domains[:4])                                                            # four keep the tests quick
        base = dict(runner='"standin"', every_hours=0.0003, review_every_hours=0.002, digest_every_hours=0.001, tick_seconds=0.1, url='"http://127.0.0.1:9"', model='"http://127.0.0.1:9"', search='"http://127.0.0.1:9"')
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

class Helpers:
    """Pretend ChromaDB, search tool and open model on one local port."""
    def __init__(self):
        self.boxes, self.down, self.asked, self.say = {"records": {}, "notes": {}}, False, [], None
        me = self
        class H(http.server.BaseHTTPRequestHandler):
            def reply(self, body, code=200): self.send_response(code); self.end_headers(); self.wfile.write(json.dumps(body).encode())
            def do_GET(self):                                                                       # search
                q = parse_qs(urlsplit(self.path).query)["q"][0]
                self.reply({"results": [{"url": f"https://site{n}.example/p{len(me.asked)}", "title": q} for n in range(3)] + [{"url": "https://dictionary.example/do", "title": "Do: meaning"}] + [{"url": "https://site9.example/a.pdf"}, {"url": "ftp://bad"}], "unresponsive_engines": []})
                me.asked.append(self.path)
            def do_POST(self):
                b = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if me.down: return self.reply({}, 503)
                if "messages" in b: return self.reply({"choices": [{"message": {"content": json.dumps(me.say(b))}}], "timings": {"prompt_per_second": 20.0, "predicted_per_second": 4.8}})
                box = me.boxes[b["name"]]
                if self.path == "/save": box.update({i["id"]: i for i in b["items"]}); return self.reply({"saved": len(b["items"])})
                if self.path == "/ids": return self.reply({"ids": list(box)})
                self.reply({"found": [[k, 0.9] for k, i in box.items() if b["domain"] in ("", i["about"]["domain"])][:b["limit"]]})
            def log_message(self, *a): pass
        self.s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H); threading.Thread(target=self.s.serve_forever, daemon=True).start()
        self.url = f'"http://127.0.0.1:{self.s.server_port}"'

@pytest.fixture
def helpers():
    h = Helpers(); yield h; h.s.shutdown()

def test_chroma_saves_searches_and_survives_outage(lab, helpers):
    h = helpers; h.down = True
    l = lab(every_hours=5, url=h.url); l.cli("start"); l.serve(); l.wait(DONE, 4)
    l.wait("select count(*) from notices where key like 'chroma-%'")                               # outage reported, research continued
    assert l.n("select count(*) from records where in_chroma is not null") == 0
    h.down = False; l.wait("select count(*)=0 from records where in_chroma is null", 1, 30)
    assert len(h.boxes["records"]) == l.n("select count(*) from records") and "in ChromaDB now" in l.cli("chroma")
    r = subprocess.run([sys.executable, "-c", "from app import store; print(len(store.search('operators lose time', 'defense')))"], env=l.env, capture_output=True, text=True)
    assert int(r.stdout) > 0, r.stderr

READ = """
import json, sys
from app import reader, store, web
store.init(); web.read = lambda url: (_ for _ in ()).throw(web.PageError("no")) if "site1" in url else "Intro.\\n" + "Clinics spend 14 hours a week on forms, says " + url + ".\\n" + "x" * 300
for _ in range(int(sys.argv[1])):
    try: reader.step()
    except reader.Wait as e: print("WAIT", e); break
"""

def test_reader_collects_and_claude_decides(lab, helpers):
    def say(b):
        text = b["messages"][1]["content"]
        if text.startswith("{"): return {"questions": ["Which brand new question did the reader think of?"]}
        url = re.search(r"says (\S+)\.\n", text)[1]
        return {"findings": [{"claim": "Forms take time", "quote": f"Clinics spend 14 hours a week on forms, says {url}."},
                             {"claim": "Invented", "quote": "This sentence was invented by the model and is nowhere on the page."}]}
    h = helpers; h.say = say
    l = lab(every_hours=5, url=h.url, model=h.url, search=h.url)
    go = lambda n: subprocess.run([sys.executable, "-c", READ, str(n)], env=l.env, capture_output=True, text=True, timeout=60)
    assert "WAIT The run is stopped" in go(1).stdout                                               # nothing before a run starts
    l.cli("start"); r = go(16); assert r.returncode == 0, r.stderr
    assert l.n("select count(distinct domain) from links") == 4                                    # every domain's first question comes first
    assert l.n("select count(*) from links where url like '%.pdf' or url like 'ftp%' or url like '%dictionary%'") == 0
    assert l.n("select count(*) from links where status='failed'") > 0                             # an unreadable page is skipped
    assert l.n("select count(*) from notes") == l.n("select count(*) from links where status='read'") == len(h.boxes["notes"]) > 0
    assert l.n("select count(*) from notes where quote like '%invented%'") == 0                    # a made-up quote never becomes a note
    assert l.n("select count(*) from records") == 0                                                # and no note is evidence yet
    assert "notes so far" in l.cli("status") and "Forms take time" in l.cli("notes")
    l.cli("reader", "off"); assert "WAIT Switched off" in go(1).stdout; l.cli("reader", "on")
    waiting = l.n("select count(*) from notes"); l.serve(); l.wait(DONE, 4)
    assert l.n("select count(*) from notes where status='offered'") == 0
    kept, dropped = l.n("select count(*) from notes where status='kept'"), l.n("select count(*) from notes where status='dropped'")
    assert kept == 4 and kept + dropped == waiting                                                 # the stand-in uses one note per round
    assert l.n("select count(*) from records where kind='finding' and quote like 'Clinics spend 14 hours%'") == 4

def test_reader_thinks_of_questions_and_waits_for_the_model(lab, helpers):
    h = helpers; h.say = lambda b: {"questions": ["Which brand new question did the reader think of?"]} if b["messages"][1]["content"].startswith("{") else {"findings": []}
    l = lab(url=h.url, model=h.url, search=h.url); l.cli("start")
    l.q("select 1"); c = sqlite3.connect(l.home / "orchestrator.db"); c.execute("update questions set status='done'"); c.commit(); c.close()
    go = lambda n: subprocess.run([sys.executable, "-c", READ, str(n)], env=l.env, capture_output=True, text=True, timeout=60)
    go(1); assert l.n("select count(*) from questions where source='reader' and status='queued'") == 1
    go(1); h.down = True; out = go(3).stdout
    assert "WAIT The model is loading" in out and l.n("select count(*) from links where status='read'") == 0
    h.down = False; go(3); assert l.n("select count(*) from links where status='read'") > 0        # nothing was lost

def test_web_page_shows_everything_and_stays_private(lab, helpers):
    with socket.socket() as x: x.bind(("127.0.0.1", 0)); port = x.getsockname()[1]
    h = helpers; h.say = lambda b: {"findings": [{"claim": "Forms take time", "quote": re.search(r"Clinics spend .+?\.\n", b["messages"][1]["content"])[0].strip()}]}
    l = lab(every_hours=5, review_every_hours=12, port=port, url=h.url, model=h.url, search=h.url)
    l.cli("start"); r = subprocess.run([sys.executable, "-c", READ, "8"], env=l.env, capture_output=True, text=True, timeout=60); assert r.returncode == 0, r.stderr
    web = subprocess.Popen([sys.executable, "-m", "app", "web"], env=l.env)
    def get(path, host="localhost"):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=20); c.request("GET", path, headers={"Host": f"{host}:{port}"}); r = c.getresponse()
        return r.status, r.read().decode()
    def live(): time.sleep(2.1); return json.loads(get("/api/live")[1])
    try:
        for _ in range(100):
            try: assert "Research agents" in get("/")[1]; break
            except OSError: time.sleep(0.1)
        assert get("/", "evil.example")[0] == 403 and get("/../config.toml")[0] == 404                  # other websites and other files get nothing
        x = live(); assert x["claude"]["status"] == "off" and x["model"]["notes"]["new"] == l.n("select count(*) from notes") > 0
        assert x["model"]["last"]["write"] == 4.8 and sum(i["n"] for i in x["model"]["hours"]) == x["model"]["pages"] == l.n("select count(*) from links where status='read'")
        l.mode("slow"); l.serve(); l.wait("select count(*) from calls", 2)
        x = live(); assert x["claude"]["status"] == "working" and len(x["claude"]["active"]) == 2 and sum(d["claude_now"] for d in x["domains"]) == 2
        l.kill(); l.mode(""); l.serve(); l.wait(DONE, 4); l.wait("select count(*)=0 from gaps where status='candidate'"); time.sleep(1)
        x = live(); c = x["claude"]; assert c["status"] == "waiting" and 4.9 * 3600 < c["next"]["at"] - x["now"] < 5 * 3600 and "research round" in c["next"]["why"]
        assert sum(d["findings"] for d in x["domains"]) == l.n("select count(*) from records where kind='finding'") > 0
        assert sum(d["notes"].get("kept", 0) for d in x["domains"]) == l.n("select count(*) from notes where status='kept'") > 0
        d = json.loads(get("/api/details?domain=")[1]); assert len(d["gaps"]) == l.n("select count(*) from gaps") and d["gaps"][0]["proof"][0]["quote"]
        one = json.loads(get("/api/details?domain=defense")[1]); assert {g["domain"] for k in one.values() for g in k} == {"Defense"}
    finally: web.kill(); web.wait()

def test_model_speed_ignores_a_step_seen_half_way():
    from app.dashboard import Speed
    s = Speed(); go = lambda t, took, wrote=0, task=1: s.measure({"is_processing": True, "id_task": task, "n_prompt_tokens_processed": took, "next_token": [{"n_decoded": wrote}]}, t)["per_second"]
    assert go(0, 500) is None and go(1, 1000) is None and go(26, 1500) == 20                       # 500 tokens in 25 seconds, not 1000 in 26
    assert go(30, 1500, 5) is None and go(32, 1500, 15) is None and go(34, 1500, 25) == 5
    assert go(40, 100, 0, 2) is None and s.measure({"is_processing": False}, 41) == {"stage": "idle"}

def test_friends_ask_for_agents_and_only_approvers_start_them(lab, tmp_path):
    issues, comments, clock = [], [], [1_800_000_000]
    stamp = lambda t: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps((comments if "/comments" in self.path else issues)[::-1]).encode()
            self.send_response_only(200); self.send_header("Date", self.date_time_string(clock[0])); self.end_headers(); self.wfile.write(body)
        def log_message(self, *a): pass
    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H); threading.Thread(target=s.serve_forever, daemon=True).start()
    form = lambda name, who="Claude and Qwen": f"### Agent name\n\n{name}\n\n### What it researches\n\nInsurance needs of homes near forests.\n\n### First questions\n\n1. What do insurers say is missing in wildfire data?\n2. What do owners pay for cover today?\n\n### Who works on it\n\n{who}\n"
    def ask(body, title="New agent: x"): issues.append({"number": len(issues) + 1, "title": title, "body": body, "state": "open", "user": {"login": "friend"}}); return len(issues)
    def reply(n, who, word): clock[0] += 10; comments.append({"issue_url": f"https://x/issues/{n}", "user": {"login": who}, "body": word, "created_at": stamp(clock[0])}); clock[0] += 10
    l = lab(url='"http://127.0.0.1:9"', every_hours=5, review_every_hours=12); l.cli("start")
    env = l.env | {"ORCH_GITHUB_API": f"http://127.0.0.1:{s.server_port}"}
    def look():
        r = subprocess.run([sys.executable, "-c", "from app import website; website.time.time = lambda: %d; website.check_requests()" % clock[0]], env=env, capture_output=True, text=True, timeout=30); assert r.returncode == 0, r.stderr
        clock[0] += 10
    state = lambda n: l.q("select status, problem from requests where number=?", n)[0]
    try:
        a = ask(form("Wildfire cover")); b = ask(form("Defense")); c = ask("nonsense"); ask(form("Not a request"), "Hello"); look()
        assert state(a) == ("waiting", "") and "already exists" in state(b)[1] and state(c)[0] == "unclear" and l.n("select count(*) from requests") == 3
        assert l.n("select count(*) from notices where key like 'request-%'") == 1
        reply(a, "friend", "approve"); reply(a, "ajju1501x", "approve"); reply(b, "ajju1501", "approve"); look()
        assert state(a)[0] == "waiting" and state(b)[0] == "unclear"                                   # only approvers count
        reply(a, "ajju1501", "approve"); issues[a - 1]["body"] = form("Something else"); look()
        assert state(a)[0] == "waiting" and not (l.home / "domains.json").exists()                     # edited after the yes: ask again
        reply(a, "Ajju1501", "Approve."); issues[a - 1]["state"] = "closed"; look()
        added = json.loads((l.home / "domains.json").read_text()); assert state(a)[0] == "approved" and list(added) == ["team-something-else"]
        assert l.n("select count(*) from questions where domain='team-something-else'") == 2
        d = ask(form("Quiet one", "Qwen only")); look(); reply(d, "ajju1501", "approve")
        l.serve(); l.wait("select count(*) from rounds where domain='team-something-else' and status='done'")   # the running orchestrator picks them up
        look(); time.sleep(1.5); assert l.n("select count(*) from questions where domain='team-quiet-one'") == 2 and l.n("select count(*) from rounds where domain='team-quiet-one'") == 0
        reply(a, "friend", "stop"); look(); assert state(a)[0] == "approved"
        reply(a, "ajju1501", "stop"); look(); assert state(a)[0] == "stopped" and json.loads((l.home / "domains.json").read_text())["team-something-else"]["off"]
        reply(a, "ajju1501", "approve"); look(); assert state(a)[0] == "approved"
        e = ask(form("Unwanted")); look(); reply(e, "ajju1501", "reject"); look(); assert state(e)[0] == "rejected"
    finally: s.shutdown()

def test_website_gets_the_data_but_nothing_private(lab, tmp_path):
    repo = tmp_path / "site.git"; subprocess.run(["git", "init", "-q", "--bare", str(repo)], check=True)
    l = lab(every_hours=5, review_every_hours=12); (tmp_path / "config.toml").write_text((tmp_path / "config.toml").read_text().replace("[website]", f'[website]\npush = "{repo}"'))
    l.cli("start"); l.serve(); l.wait(DONE, 4); l.wait("select count(*)=0 from gaps where status='candidate'")
    go = lambda: subprocess.run([sys.executable, "-c", "from app import website; website.publish()"], env=l.env, capture_output=True, text=True, timeout=60)
    r = go(); assert r.returncode == 0, r.stderr; assert go().returncode == 0
    show = lambda *a: subprocess.run(["git", "--git-dir", str(repo), *a], capture_output=True, text=True).stdout
    data = json.loads(show("show", "data:data.json")); assert len(data["gaps"]) == l.n("select count(*) from gaps") and len(data["domains"]) == 4
    assert show("rev-list", "--count", "data").strip() == "1"                                          # old copies do not pile up
    (l.home / "ntfy_topic").write_text("Clinics-secret"); c = sqlite3.connect(l.home / "orchestrator.db"); c.execute("update gaps set title='Clinics-secret' where id=1"); c.commit(); c.close()
    r = go(); assert r.returncode and "private" in r.stderr

def test_server_health(lab, tmp_path):
    l = lab(); p, g = tmp_path / "proc", tmp_path / "cg/x"; (p / "net").mkdir(parents=True); g.mkdir(parents=True)
    (p / "meminfo").write_text("MemTotal: 1000 kB\nMemFree: 1 kB\nMemAvailable: 600 kB\n"); (p / "loadavg").write_text("1.50 1 1 1/2 3"); (p / "uptime").write_text("100.0 5"); (g / "memory.stat").write_text("anon 700\nfile 9000\nkernel 50\n")
    r = subprocess.run([sys.executable, "-c", """
import sys, pathlib
from app import health as h, store
store.init(); p = h.PROC = pathlib.Path(sys.argv[1]); h.CGROUP = pathlib.Path(sys.argv[2]); ns = 0
h.programs = lambda: {"reader-model": {"ActiveState": "active", "CPUUsageNSec": str(ns), "ActiveEnterTimestampMonotonic": "1000000", "NRestarts": "2", "ControlGroup": "/x"}, "chroma": {"ActiveState": "failed", "CPUUsageNSec": "[not set]"}}
def at(t, busy, idle, down):
    (p / "stat").write_text(f"cpu {busy} 0 0 {idle} 0 0 0 0 0 0\\ncpu0 1\\ncpu1 1\\nintr 5\\n"); (p / "net/dev").write_text(f"Inter-| x\\n lo: 9 0 0 0 0 0 0 0 9 0\\n eth: {down} 0 0 0 0 0 0 0 {down * 2} 0\\n"); return h.measure(t)
a = at(1000, 100, 100, 50); assert a["cpu"] is None and a["history"] == [] and a["cores"] == 2 and a["memory"] == {"used": 400 * 1024, "total": 1000 * 1024}
ns = 60 * 10**9; b = at(1100, 400, 200, 1050); q, c = b["programs"][0], b["programs"][4]
assert b["cpu"] == 75 and b["net"] == {"down": 10, "up": 20} and b["history"] == [[1100, 75, 40]] and q["cpu"] == 30 and q["memory"] == 750 and q["restarts"] == 2 and not c["on"] and c["memory"] is None
assert at(1105, 900, 900, 9999) == b                                     # asked again too soon
ns = 5; r = at(1200, 5, 5, 5); assert r["cpu"] is None and r["programs"][0]["cpu"] is None and len(r["history"]) == 1   # after a restart
ns = 6; assert len(at(1101 + 86400, 50, 50, 50)["history"]) == 1        # only the last 24 hours
h.PROC = pathlib.Path("/nowhere"); assert h.measure(9e9) is None
""", str(p), str(tmp_path / "cg")], env=l.env, capture_output=True, text=True, timeout=30); assert r.returncode == 0, r.stderr

def test_failed_round_gives_notes_back(lab):
    l = lab(); l.cli("start")
    r = subprocess.run([sys.executable, "-c", """
from app import orchestrator, reader, store
store.run("insert into rounds(id,domain,question_id,started,attempts) values('r-1','defense',1,1,1)")
store.run("insert into notes(key,domain,question_id,claim,quote,url,created) values('k','defense',1,'c','q','u',1)")
q = store.one("select * from questions where id=1")
assert len(reader.offer("r-1", "defense", q)) == 1 and reader.offer("r-2", "defense", q) == [] and len(reader.offer("r-1", "defense", q)) == 1
orchestrator.round_failed("r-1", "test")
assert store.value("select status from notes") == "new"
"""], env=l.env, capture_output=True, text=True); assert r.returncode == 0, r.stderr

def test_search_uses_key_words():
    from app import reader
    assert reader.key_words("Do audits or surveys show that clinics lose money? The search limit was hit.") == ["audits", "surveys", "show", "clinics", "lose", "money"]
    assert reader.key_words("Find a second, independent source for this need: Cheaper F-35 parts") == ["Cheaper", "F-35", "parts"]

def test_long_pages_keep_the_useful_parts():
    from app import reader
    text = "\n".join(["Filler about nothing at all. " * 20] * 200 + ["Nurses lose 14% of billing hours to paper forms."] + ["More filler text here. " * 20] * 200)
    short = reader.shorten(text, "How many billing hours do nurses lose to forms?")
    assert "Nurses lose 14%" in short and len(short) <= reader.R["page_characters"] * 1.01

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
