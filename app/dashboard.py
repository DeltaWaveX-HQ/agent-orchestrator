"""The web page: what every agent is doing now, and what came out of it. It only reads, and only this machine can open it."""
import collections, http.server, json, sys, threading, time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from . import orchestrator, reader, store
from .store import CFG, DOMAINS

PAGE = Path(__file__).with_suffix(".html")
HOUR = 3600
DOING = {"research": ("Researcher", "is looking for the answer to"), "checker": ("Checker", "is trying to disprove this gap"),
         "database": ("Database agent", "is summarising what was found for"), "answer": ("Database agent", "is answering another agent"),
         "main": ("Main agent", "is reviewing progress and choosing the next questions"), "report": ("Main agent", "is writing the report")}

def name(d): return DOMAINS.get(d, {}).get("name", "")

# ---------- Claude ----------

def alive(n): return n - (store.get("heartbeat") or 0) < 30

def working(n):
    """The agents at work now, with the pages each has read."""
    out = store.rows("select * from calls where seconds=0 and ts>=? order by ts", store.get("serving_since") or n) if alive(n) else []
    for c in out:
        c["pages"] = [r["url"] for r in store.rows("select url from pages where round_id=? order by fetched desc", c["round_id"])] if c["role"] in ("research", "checker") else []
    return out

def upcoming(n):
    """(time, domain, question) for every domain's next round, soonest first."""
    last = {r["domain"]: r for r in store.rows("select domain, max(started) t, sum(status='running') busy from rounds group by domain")}
    soon = sorted((max(orchestrator.next_round(last[d]["t"]), n) if d in last else n, i, d) for i, d in enumerate(DOMAINS)
                  if not store.get(f"paused:{d}") and store.active(d, claude=True) and not (d in last and last[d]["busy"]))
    out = [(t, d, store.one(orchestrator.QUEUE, d, 1)) for t, _, d in soon]
    return [(t, d, q["text"]) for t, d, q in out if q]

def claude(n):
    state, ends, active, soon = store.get("state", "not started"), store.get("ends") or 0, working(n), upcoming(n)
    calls, limit = store.calls_today(), store.call_limit()
    paused = max(store.get("paused_until") or 0, store.midnight() + 24 * HOUR if calls >= limit else 0)
    # Everything that can start an agent, as the orchestrator's clock decides it.
    wake = [(t, f"{name(d)} research round") for t, d, _ in soon[:1]]
    wake += [(r["t"], "trying a round again") for r in store.rows("select min(not_before) t from rounds where status='running'") if r["t"] is not None]
    wake += [(r["t"], "checking a new gap") for r in store.rows("select min(not_before) t from gaps where status='candidate'") if r["t"] is not None]
    waiting = store.value("select count(*) from questions where status='queued'")
    wake.append(((store.get("last_review") or store.get("started") or n) + CFG["run"]["review_every_hours"] * HOUR * (1 if waiting else .25), "main agent reviews progress"))
    at, why = min(wake)
    if ends and at >= ends: at, why = ends, "writing the final report"
    if paused > n and paused > at: at = paused; why += " (after the usage or daily limit)"
    status = "off" if not alive(n) else state if state != "running" else "working" if active else "waiting"
    return {"status": status, "ends": ends, "calls": calls, "limit": limit, "paused_until": paused if paused > n else 0,
            "next": {"at": max(at, n), "why": why} if status in ("working", "waiting") else None, "note": store.get("review_note", ""),
            "active": [{"who": DOING[c["role"]][0], "what": DOING[c["role"]][1], "domain": name(c["domain"]), "about": c["about"] or "",
                        "since": c["ts"], "pages": len(c["pages"]), "last": c["pages"][0] if c["pages"] else ""} for c in active],
            "soon": [{"at": t, "domain": name(d), "question": q} for t, d, q in soon[:5] if t < ends or not ends]}

# ---------- the open model ----------

class Speed:
    """Asks the model how fast it is going, but only while somebody has the page open."""
    def __init__(self):
        self.seen, self.now, self.task, self.marks = 0, None, None, collections.deque()
        threading.Thread(target=self.loop, daemon=True).start()
    def loop(self):
        while True:
            if time.time() - self.seen > 30: self.now = None; time.sleep(.5); continue
            try: self.now = self.measure(reader.get(f"{reader.R['model']}/slots", seconds=40)[0], time.time())
            except (OSError, ValueError, LookupError, TypeError): self.now = {"stage": "not answering"}
            time.sleep(2)
    def measure(self, s, t):
        if not s["is_processing"]: self.marks.clear(); return {"stage": "idle"}
        wrote, took = s["next_token"][0]["n_decoded"], s["n_prompt_tokens_processed"]
        stage, n = ("writing", wrote) if wrote else ("reading", took)
        if self.task != (s["id_task"], stage): self.task = (s["id_task"], stage); self.marks.clear()
        if not self.marks or n != self.marks[-1][1]: self.marks.append((t, n))   # reading moves in big steps, so only changes count
        while len(self.marks) > 5: self.marks.popleft()
        if len(self.marks) < 3: return {"stage": stage, "tokens": n, "per_second": None}
        (a, x), (b, y) = self.marks[1], self.marks[-1]   # the first one may have been seen half way through a step
        return {"stage": stage, "tokens": n, "per_second": (y - x) / (b - a)}

def model(n, live):
    r = store.get("reader") or {}
    what = "off" if not CFG["reader"]["on"] or n - r.get("since", 0) > 1500 else r["what"]
    page = r.get("about", "") if what == "reading" else ""
    q = store.value("select q.text from links l join questions q on q.id=l.question_id where l.url=? order by l.id desc limit 1", page) if page else ""
    hours = {r["h"]: r["n"] for r in store.rows("select strftime('%d %H', read, 'unixepoch', 'localtime') h, count(*) n from links where status='read' and read>? group by 1", n - 24 * HOUR)}
    marks = [time.localtime(n - i * HOUR) for i in range(23, -1, -1)]
    notes = {r["status"]: r["n"] for r in store.rows("select status, count(*) n from notes group by 1")}
    return {"what": what, "domain": name(r.get("domain")), "page": page, "about": "" if page else r.get("about", ""), "question": q or "", "since": r.get("since", 0),
            "live": live, "last": store.get("speed"), "today": reader.pages_today(), "limit": CFG["reader"]["pages_per_day"],
            "pages": store.value("select count(*) from links where status='read'"), "failed": store.value("select count(*) from links where status='failed'"),
            "notes": notes, "hours": [{"hour": time.strftime("%H:00", m), "n": hours.get(time.strftime("%d %H", m), 0)} for m in marks],
            "free_gb": round(reader.free_gb(), 1)}

# ---------- every domain ----------

def domains(n):
    def count(sql):
        out = collections.defaultdict(dict)
        for r in store.rows(sql): out[r["domain"]][r["status"]] = r["n"]
        return out
    rounds, gaps, notes, links = (count(f"select domain, status, count(*) n from {t} group by 1,2") for t in ("rounds", "gaps", "notes", "links"))
    found = count("select domain, kind status, count(*) n from records group by 1,2")
    own = count("select domain, 'read' status, count(*) n from (select r.domain, p.url from pages p join rounds r on r.id=p.round_id "
                "union all select g.domain, p.url from pages p join gaps g on p.round_id='check-'||g.id) group by 1")
    left = count("select domain, status, count(*) n from questions where status='queued' group by 1")
    due, busy, r = {d: t for t, d, _ in upcoming(n)}, {c["domain"] for c in working(n)}, store.get("reader") or {}
    return [{"id": d, "name": x["name"], "scope": x["scope"], "off": bool(x.get("off")), "claude": x.get("claude", True), "added": "request" in x, "paused": bool(store.get(f"paused:{d}")), "claude_now": d in busy, "due": due.get(d),
             "model_now": r.get("domain") == d and r.get("what") != "waiting" and n - r.get("since", 0) < 1500,
             "rounds": rounds[d].get("done", 0), "model_pages": links[d].get("read", 0), "claude_pages": own[d].get("read", 0),
             "notes": notes[d], "findings": found[d].get("finding", 0), "gaps": gaps[d], "questions": left[d].get("queued", 0)} for d, x in DOMAINS.items()]

def details(d):
    """Claude's judgments, rounds, notes and pages, for one domain or for all of them."""
    d = d if d in DOMAINS else None
    pick = lambda sql: store.rows(sql, d, d)
    proof = lambda keys: [{"claim": e["title"], "quote": e["quote"], "url": e["url"], "published": e["published"]} for e in orchestrator.evidence(keys)]
    gaps = []
    for g in pick("select * from gaps where (? is null or domain=?) order by score is null, score desc, id desc"):
        b = json.loads(g["body"])
        gaps.append({"id": g["id"], "domain": name(g["domain"]), "title": g["title"], "status": g["status"], "score": g["score"], "scores": b.get("scores", {}),
                     **{k: b.get(k, "") for k in ("who", "problem", "solutions", "why_open", "market", "against")},
                     "proof": proof(b.get("evidence", [])), "proof_against": proof(b.get("against_keys", []))})
    rounds = pick("select r.id, r.domain, r.status, r.finished, r.checked, r.summary, r.error, q.text question, (select count(*) from gaps g where g.round_id=r.id) gaps, "
                  "(select count(*) from notes n where n.round_id=r.id and n.status='kept') kept, (select count(*) from notes n where n.round_id=r.id and n.status='dropped') dropped "
                  "from rounds r join questions q on q.id=r.question_id where (? is null or r.domain=?) order by r.started desc limit 40")
    for r in rounds:
        checked, summary = json.loads(r.pop("checked") or "{}"), json.loads(r["summary"] or "{}")
        r |= {"domain": name(r["domain"]), "findings": checked.get("kept", 0), "bad_quotes": checked.get("dropped", 0), "summary": summary.get("summary", "")}
    notes = pick("select id, domain, status, claim, quote, url, created from notes where (? is null or domain=?) order by id desc limit 60")
    pages = pick("select l.domain, l.url, l.status, l.read, (select count(*) from notes n where n.url=l.url and n.question_id=l.question_id) notes "
                 "from links l where (? is null or l.domain=?) and l.status!='new' order by l.read desc limit 60")
    for r in notes + pages: r["domain"] = name(r["domain"])
    return {"gaps": gaps, "rounds": rounds, "notes": notes, "pages": pages}

# ---------- the small web server ----------

class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if (self.headers.get("Host") or "").rsplit(":", 1)[0] not in ("localhost", "127.0.0.1"): return self.reply(403, b"Open this page as localhost.")   # other websites cannot read it
        u = urlsplit(self.path)
        try:
            if u.path == "/": self.reply(200, PAGE.read_bytes(), "text/html; charset=utf-8")
            elif u.path == "/api/live": self.reply(200, self.server.live(), "application/json")
            elif u.path == "/api/details": self.reply(200, json.dumps(details(parse_qs(u.query).get("domain", [""])[0])).encode(), "application/json")
            else: self.reply(404, b"Not found")
        except (BrokenPipeError, ConnectionResetError): pass   # the page was closed
        except Exception as e:
            print(f"{u.path}: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
            self.reply(500, b"The page could not read the data.")
    def reply(self, code, body, kind="text/plain"):
        self.send_response(code)
        for k, v in {"Content-Type": kind, "Content-Length": len(body), "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
                     "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; img-src data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"}.items(): self.send_header(k, str(v))
        self.end_headers(); self.wfile.write(body)
    def log_message(self, *a): pass

class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    def __init__(self, port):
        super().__init__(("127.0.0.1", port), Handler)
        self.speed, self.lock, self.made, self.body = Speed(), threading.Lock(), 0, b""
    def live(self):
        with self.lock:   # many open pages cost no more than one
            n = self.speed.seen = time.time(); store.refresh()
            if n - self.made > 2:
                self.body = json.dumps({"now": n, "claude": claude(n), "model": model(n, self.speed.now), "domains": domains(n)}).encode(); self.made = n
            return self.body

def serve():
    s = Server(CFG["dashboard"]["port"])
    print(f"Open http://localhost:{s.server_port} on this machine.", flush=True)
    try: s.serve_forever()
    except KeyboardInterrupt: pass
