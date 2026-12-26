"""Decides what runs and when. Plain code: agents suggest, this file decides, checks and saves."""
import fcntl, json, re, time, unicodedata, urllib.request
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit
from . import agents, chroma, store
from .store import CFG, DOMAINS

HOUR = 3600
LIM = CFG["limits"]
QUEUE = ("select id,text,searched from questions where domain=? and status='queued' order by case when source='main' then 0 "
         "when source like 'asked by%' then 1 when source='proof' then 2 when source='reader' then 4 else 3 end, id limit ?")

# ---------- checking proof ----------

def plain(s):
    s = unicodedata.normalize("NFKC", str(s)).translate(str.maketrans("‘’“”–—‐‑", "''\"\"----"))
    return " ".join(s.split()).casefold()

def verified(round_id, findings):
    """Keep only findings whose quote really is on the page the agent opened."""
    urls = [f["url"].strip() for f in findings]
    pages = store.rows(f"select url,text from pages where round_id=? or (round_id='reader' and url in ({','.join('?' * len(urls))}))", round_id, *urls)
    pages = [(p["url"], plain(p["text"])) for p in pages]
    return [len(plain(f["quote"])) >= 25 and any(u == url and plain(f["quote"]) in text for u, text in pages) for f, url in zip(findings, urls)]

def site(url):
    p = (urlsplit(url).hostname or "").lower().split(".")
    return ".".join(p[-3:] if len(p) > 2 and len(p[-1]) == 2 and p[-2] in {"co", "com", "org", "gov", "ac", "net", "edu", "nic"} else p[-2:])

def evidence(keys):
    marks = ",".join("?" * len(keys))
    return store.rows(f"select key,title,quote,url,published from records where key in ({marks})", *keys) if keys else []

# ---------- one research round ----------

def research_round(rid):
    r = store.one("select * from rounds where id=?", rid)
    q = store.one("select * from questions where id=?", r["question_id"])
    d = r["domain"]
    # Each stage is saved when it finishes, so a restart continues from the next one.
    if not r["research"]:
        known = store.rows("select id,title from gaps where domain=? and status!='rejected' order by id desc limit 30", d)
        no = [g["title"] for g in store.rows("select title from gaps where domain=? and status='rejected' limit 30", d)]
        out = agents.run("research", {"domain": DOMAINS[d]["name"], "scope": DOMAINS[d]["scope"], "question": q["text"],
                                      "known_gaps": known, "already_rejected": no,
                                      "collected_notes": [{k: n[k] for k in ("claim", "quote", "url")} for n in reader.offer(rid, d, q)]}, d, rid)
        r["research"] = json.dumps(out)
        store.run("update rounds set research=? where id=?", r["research"], rid)
    out = json.loads(r["research"])
    good = verified(rid, out["findings"])
    findings = [f for f, ok in zip(out["findings"], good) if ok]
    if not r["summary"]:
        s = agents.run("database", {"question": q["text"], "findings": findings, "gaps": [g["title"] for g in out["gaps"]]}, d, rid)
        r["summary"] = json.dumps(s)
        store.run("update rounds set summary=? where id=?", r["summary"], rid)
    save_round(rid, d, q, out, good, json.loads(r["summary"]))

def save_round(rid, d, q, out, good, summary):
    dropped, now = good.count(False), time.time()
    with store.tx() as c:
        if c.execute("select status from rounds where id=?", (rid,)).fetchone()[0] != "running": return
        keys = {}
        for n, f in enumerate(out["findings"]):
            if good[n]:
                keys[n] = store.record_key(rid, f["url"], f["quote"])
                store.add_record(c, keys[n], "finding", d, rid, f["claim"], f["claim"], f["url"].strip(), f["quote"], f["published"])
        new = 0
        for g in out["gaps"]:
            proof = [keys[n] for n in dict.fromkeys(g["evidence"]) if n in keys]
            if not proof: continue
            old = c.execute("select * from gaps where id=? and domain=?", (g["existing_id"], d)).fetchone() or \
                  c.execute("select * from gaps where domain=? and title=?", (d, g["title"][:200])).fetchone()
            body = json.loads(old["body"]) if old else {k: g[k] for k in ("who", "problem", "solutions", "why_open")} | \
                   {"evidence": [], "market": "", "market_key": ""}
            body["evidence"] = list(dict.fromkeys(body["evidence"] + proof))
            if g["market_evidence"] in keys: body |= {"market": g["market"], "market_key": keys[g["market_evidence"]]}
            urls = [c.execute("select url from records where key=?", (k,)).fetchone()[0] for k in body["evidence"]]
            enough = len({site(u) for u in urls}) >= 2
            if old:
                if old["status"] == "thin" and enough: c.execute("update gaps set status='candidate' where id=?", (old["id"],))
                c.execute("update gaps set body=? where id=?", (json.dumps(body), old["id"]))
            else:
                c.execute("insert into gaps(domain,title,body,status,round_id,created) values(?,?,?,?,?,?)",
                          (d, g["title"][:200], json.dumps(body), "candidate" if enough else "thin", rid, now))
                new += 1
            if not enough: store.add_question(c, d, f"Find a second, independent source for this need: {g['title']}", "proof")
        reader.settle(c, rid, [f for f, ok in zip(out["findings"], good) if ok])
        for text in out["next_questions"][:3]: store.add_question(c, d, text, "follow-up")
        store.add_record(c, f"summary-{rid}", "round_summary", d, rid, q["text"], summary["summary"])
        c.execute("update rounds set status='done',finished=?,checked=? where id=?", (now, json.dumps({"kept": len(keys), "dropped": dropped}), rid))
        c.execute("update questions set status='done' where id=?", (q["id"],))
        store.put(f"fails:{d}", 0, c)
        store.notice(f"round-{rid}", f"{DOMAINS[d]['name']}: {len(keys)} findings, {new} new gaps",
                     q["text"] + (f"\n{dropped} dropped: quote not on the page." if dropped else ""), 2, c)

def round_failed(rid, why):
    r = store.one("select * from rounds where id=?", rid)
    d, tries = r["domain"], r["attempts"] + 1
    store.event(f"{rid} try {tries} failed: {why}")
    with store.tx() as c:
        if tries < LIM["attempts"]:
            c.execute("update rounds set attempts=?,not_before=?,error=? where id=?", (tries, time.time() + 60 * CFG["run"].get("speed", 1), why, rid))
            return
        c.execute("update rounds set attempts=?,status='failed',finished=?,error=? where id=?", (tries, time.time(), why, rid))
        c.execute("update questions set status='failed' where id=?", (r["question_id"],))
        reader.give_back(c, rid)
        fails = json.loads((c.execute("select v from settings where k=?", (f"fails:{d}",)).fetchone() or ["0"])[0]) + 1
        store.put(f"fails:{d}", fails, c)
        store.notice(f"failed-{rid}", f"{DOMAINS[d]['name']}: round skipped", why, 3, c)
        if fails >= LIM["fails_before_pause"]:
            store.put(f"paused:{d}", True, c)
            store.notice(f"paused-{rid}", f"{DOMAINS[d]['name']} paused", f"{fails} rounds failed in a row. Last problem: {why}", 5, c)

# ---------- checker, main agent, report ----------

def check_gap(gid):
    g = store.one("select * from gaps where id=?", gid)
    body, cid = json.loads(g["body"]), f"check-{gid}"
    out = agents.run("checker", {"domain": DOMAINS[g["domain"]]["name"], "gap": g["title"], "details": body,
                                 "proof": evidence(body["evidence"])}, g["domain"], cid)
    good = verified(cid, out["findings"])
    status = out["verdict"]
    if status == "rejected" and not any(good): status = "weak"   # rejecting needs proof too
    with store.tx() as c:
        against = []
        for f, ok in zip(out["findings"], good):
            if ok:
                against.append(store.record_key(cid, f["url"], f["quote"]))
                store.add_record(c, against[-1], "counter_evidence", g["domain"], cid, f["claim"], f["claim"], f["url"].strip(), f["quote"], f["published"])
        body |= {"against": out["against"], "against_keys": against, "scores": out["scores"]}
        c.execute("update gaps set status=?,score=?,body=? where id=?", (status, sum(out["scores"].values()), json.dumps(body), gid))
        store.add_record(c, f"gap-{gid}", "gap", g["domain"], cid, g["title"], f"{body['problem']} For: {body['who']}. Status: {status}. Against: {out['against']}")
        if status == "supported":
            store.notice(f"gap-{gid}", f"Gap found in {DOMAINS[g['domain']]['name']}, {sum(out['scores'].values())}/25", g["title"], 3, c)

def gap_failed(gid, why):
    store.event(f"check of gap {gid} failed: {why}")
    store.run("update gaps set attempts=attempts+1, not_before=?, status=case when attempts+1>=? then 'unchecked' else status end where id=?",
              time.time() + 60 * CFG["run"].get("speed", 1), LIM["attempts"], gid)

def review():
    out = agents.run("main", {"domains": {d: {"name": x["name"], "scope": x["scope"],
        "queued": store.rows("select id,text from questions where domain=? and status='queued'", d),
        "asked": [r["text"] for r in store.rows("select text from questions where domain=? and status!='queued' order by id desc limit 40", d)],
        "gaps": store.rows("select title,status,score from gaps where domain=? order by id desc limit 30", d)} for d, x in DOMAINS.items()}})
    with store.tx() as c:
        for i in out["drop"]: c.execute("update questions set status='dropped' where id=? and status='queued'", (i,))
        count = {}
        for q in out["questions"]:
            count[q["domain"]] = count.get(q["domain"], 0) + 1
            if count[q["domain"]] <= 4: store.add_question(c, q["domain"], q["text"], "main")
        store.put("review_note", out["note"], c)
        c.execute("insert into events values(?,?)", (time.time(), f"Main agent: {out['note']}"[:500]))

def write_report():
    gaps = store.rows("select * from gaps order by score desc")
    good = [g for g in gaps if g["status"] == "supported"]
    def brief(g):
        b = json.loads(g["body"])
        return {k: g[k] for k in ("domain", "title", "status", "score")} | {k: b.get(k, "") for k in ("problem", "market", "solutions", "against")} | \
               {"sources": sorted({site(e["url"]) for e in evidence(b["evidence"])})}
    try: intro = agents.run("report", {"gaps": [brief(g) for g in gaps if g["status"] in ("supported", "weak")][:60]})
    except (agents.AgentError, agents.Paused): intro = {"overview": "The main agent was not available to write an overview.", "cross_domain": "Not reviewed."}
    clean = lambda s: " ".join(str(s).split()).replace("<", "&lt;")
    L = ["# Market gap report", "", clean(intro["overview"]), "", "## Links between domains", "", clean(intro["cross_domain"])]
    def cite(keys): return [f'- "{clean(e["quote"])}" ([{site(e["url"])}]({e["url"]}){", " + clean(e["published"]) if e["published"] else ""})' for e in evidence(keys)]
    for d, x in DOMAINS.items():
        mine = [g for g in gaps if g["domain"] == d]
        L += ["", f"## {x['name']}", "", ", ".join(f"{sum(g['status'] == s for g in mine)} {s}" for s in ("supported", "weak", "rejected", "thin", "unchecked", "candidate"))]
        for g in mine:
            if g["status"] not in ("supported", "weak"): continue
            b = json.loads(g["body"])
            L += ["", f"### {clean(g['title'])} ({g['status']}, {g['score']}/25)", "", f"**Who:** {clean(b['who'])}", "", f"**Problem:** {clean(b['problem'])}", "",
                  f"**Market:** {clean(b['market']) or 'No proven figure found.'}", "", f"**Current solutions:** {clean(b['solutions'])}", "", f"**Why still open:** {clean(b['why_open'])}", "",
                  f"**Evidence against:** {clean(b.get('against', ''))}", "", "**Scores:** " + ", ".join(f"{k} {v}/5" for k, v in b.get("scores", {}).items()), "", "**Proof:**", ""]
            L += cite(b["evidence"]) + cite([b["market_key"]] if b["market_key"] and b["market_key"] not in b["evidence"] else [])
            if b.get("against_keys"): L += ["", "**Proof against:**", ""] + cite(b["against_keys"])
        left = store.rows("select text from questions where domain=? and status in ('queued','failed') limit 10", d)
        if left: L += ["", "**Not covered:**", ""] + [f"- {clean(q['text'])}" for q in left]
    out = store.HOME / "reports"; out.mkdir(exist_ok=True)
    (out / "final.md").write_text("\n".join(L) + "\n")
    return good

def finish():
    good = write_report()
    with store.tx() as c:
        store.put("state", "finished", c)
        top = "\n".join(f"{g['score']}/25 {DOMAINS[g['domain']]['name']}: {g['title']}" for g in good[:5]) or "No fully supported gaps."
        store.notice(f"final-{store.get('ends'):.0f}", f"Research finished: {len(good)} supported gaps", top, 4, c)

# ---------- phone messages ----------

def digest(slot):
    n = lambda sql, *a: store.value(sql, *a)
    lines = [f"{x['name']}: {n('select count(*) from rounds where domain=? and status=?', d, 'done')} rounds, "
             f"{n('select count(*) from gaps where domain=? and status=?', d, 'supported')} supported gaps"
             + (" (paused)" if store.get(f"paused:{d}") else "") for d, x in DOMAINS.items()]
    if CFG["reader"]["on"]: lines.append(f"Reader: {reader.summary()}")
    lines += [f"Agent calls today: {store.calls_today()} of {store.call_limit()}", store.get("review_note", "")]
    store.notice(f"digest-{slot}", "Progress update", "\n".join(filter(None, lines)), 3)

def send_notices():
    f = store.HOME / "ntfy_topic"
    if not f.exists(): return
    for m in store.rows("select * from notices where sent is null order by id limit 20"):
        data = json.dumps({"topic": f.read_text().strip(), "title": m["title"], "message": m["body"] or m["title"], "priority": m["priority"]}).encode()
        try: urllib.request.urlopen(urllib.request.Request(CFG["ntfy"]["server"], data=data), timeout=15).read()
        except OSError: return   # kept, and tried again later
        store.run("update notices set sent=? where id=?", time.time(), m["id"])

def send_records():
    if not chroma.on() or not store.value("select count(*) from records where in_chroma is null"): return
    try: chroma.sync()
    except chroma.ChromaError as e:
        store.notice(f"chroma-{store.midnight():.0f}", "ChromaDB is not saving", "Records are safe in the main database and will be added later. " + str(e)[:200], 4)

def next_round(last):
    """When a domain that last started at this time is due again. The round command makes every domain due once."""
    asked = store.get("round_now") or 0
    return asked if asked > last else last + CFG["run"]["every_hours"] * HOUR

def round_now():
    if store.get("state") != "running": raise SystemExit("The run is not active. Use start, resume or extend first.")
    extra = f"extra:{store.midnight():.0f}"
    with store.tx() as c:
        store.put(extra, store.get(extra, 0) + 5 * len(DOMAINS), c)   # a round takes about 5 calls per domain
        store.put("round_now", time.time(), c)
        store.put("paused_until", 0, c)

# ---------- the clock ----------

class Orchestrator:
    def __init__(self):
        self.pool, self.busy = ThreadPoolExecutor(LIM["agents_at_once"]), {}
        self.outbox, self.sending, self.next_send = ThreadPoolExecutor(1), None, 0

    def submit(self, key, work, failed):
        if key in self.busy or len(self.busy) >= LIM["agents_at_once"]: return
        def job():
            try: work()
            except agents.Paused: pass
            except Exception as e: failed(f"{type(e).__name__}: {e}"[:300])
        self.busy[key] = self.pool.submit(job)

    def tick(self):
        for k, f in list(self.busy.items()):
            if f.done():
                del self.busy[k]
                if f.exception(): store.event(f"{k} crashed: {f.exception()}")
        now = time.time()
        store.refresh()
        if now >= self.next_send:
            self.next_send = now + 10
            if not self.sending or self.sending.done():   # its own thread, so a slow network never delays the clock
                self.sending = self.outbox.submit(lambda: (send_records(), send_notices()))
        if store.get("state") != "running": return
        begun, ends = store.get("started"), store.get("ends")
        waiting = (store.get("paused_until") or 0) > now
        slot = int((now - begun) // (CFG["run"]["digest_every_hours"] * HOUR))
        if slot and now < ends: digest(f"{begun:.0f}-{slot}")
        if now >= ends and (waiting or not store.value("select count(*) from rounds where status='running'")):
            if not self.busy: self.submit("report", finish, lambda why: store.event(f"report failed: {why}"))
            return
        if waiting: return
        for r in store.rows("select id from rounds where status='running' and not_before<=? order by started", now):
            self.submit(r["id"], lambda i=r["id"]: research_round(i), lambda why, i=r["id"]: round_failed(i, why))
        if now >= ends: return
        for g in store.rows("select id from gaps where status='candidate' and not_before<=? order by id limit 2", now):
            self.submit(f"gap-{g['id']}", lambda i=g["id"]: check_gap(i), lambda why, i=g["id"]: gap_failed(i, why))
        empty = not store.value("select count(*) from questions where status='queued'")
        gap = CFG["run"]["review_every_hours"] * HOUR * (0.25 if empty else 1)
        if now - (store.get("last_review") or begun) >= gap and "review" not in self.busy and len(self.busy) < LIM["agents_at_once"]:
            store.put("last_review", now)
            self.submit("review", review, lambda why: store.event(f"review failed: {why}"))
        last = {r["domain"]: r["t"] for r in store.rows("select domain, max(started) t from rounds group by domain")}
        for d in sorted(DOMAINS, key=lambda d: last.get(d, 0)): self.start_round(d, now)   # longest wait goes first

    def start_round(self, d, now):
        if len(self.busy) >= LIM["agents_at_once"] or store.get(f"paused:{d}") or not store.active(d, claude=True): return
        with store.tx() as c:
            last = c.execute("select max(started), sum(status='running'), count(*) from rounds where domain=?", (d,)).fetchone()
            if last[1] or (last[0] and now < next_round(last[0])): return
            q = c.execute(QUEUE, (d, 1)).fetchone()
            if not q: return
            rid = f"{d}-{last[2] + 1}"
            c.execute("insert into rounds(id,domain,question_id,started) values(?,?,?,?)", (rid, d, q[0], now))
            c.execute("update questions set status='asked' where id=?", (q[0],))
        self.submit(rid, lambda: research_round(rid), lambda why: round_failed(rid, why))

def add_new_domains():
    """Give domains added to config.toml during a run their starting questions."""
    if store.get("state") not in ("running", "stopped"): return
    with store.tx() as c:
        for d, x in DOMAINS.items():
            if not c.execute("select 1 from questions where domain=?", (d,)).fetchone():
                for q in x["questions"]: store.add_question(c, d, q, "start")

def start(days):
    if store.get("state") in ("running", "stopped"): raise SystemExit("A run already exists. Use status, resume or extend.")
    if store.value("select count(*) from rounds"): raise SystemExit("This run is finished. Use extend, or move the data folder away to start fresh.")
    now = time.time()
    with store.tx() as c:
        for d, x in DOMAINS.items():
            for q in x["questions"]: store.add_question(c, d, q, "start")
        store.put("started", now, c); store.put("ends", now + days * 86400, c); store.put("state", "running", c)
        store.notice(f"start-{now:.0f}", "Research started", f"{len(DOMAINS)} domains for {days:g} days.", 3, c)

def serve(until_finished=False):
    store.init()
    lock = open(store.HOME / "lock", "w")
    try: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError: raise SystemExit("The orchestrator is already running.")
    add_new_domains()
    store.put("serving_since", time.time())
    o = Orchestrator()
    while True:
        try: o.tick()
        except Exception as e: print(f"tick: {type(e).__name__}: {e}", flush=True)
        store.put("heartbeat", time.time())
        if until_finished and store.get("state") == "finished" and not o.busy: send_records(); send_notices(); return
        time.sleep(CFG["run"].get("tick_seconds", 3))

from . import reader   # last, because the reader uses the checks above
