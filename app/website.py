"""The public website: sends it fresh data, and starts agents that friends asked for once an approver says yes.

The server only reaches out to GitHub, so nothing on it is open to the internet. Friends ask for an agent with a GitHub
issue. It starts only when somebody listed in `approvers` replies "approve", and only as it was when that person replied."""
import fcntl, hashlib, json, os, re, subprocess, tempfile, time, urllib.request
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from . import chroma, dashboard, health, store
from .store import CFG, DOMAINS

W = CFG["website"]
API = os.environ.get("ORCH_GITHUB_API", "https://api.github.com")
TITLE = "New agent:"
KEY = store.HOME / "website_key"   # may write to the website's repository only

# ---------- requests for new agents ----------

def github(path):
    q = urllib.request.Request(f"{API}/repos/{W['repo']}/{path}", headers={"Accept": "application/vnd.github+json", "User-Agent": "agent-orchestrator"})
    with urllib.request.urlopen(q, timeout=30) as r: return json.loads(r.read()), parsedate_to_datetime(r.headers["Date"]).timestamp()

def when(s): return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()

def clean(s): return " ".join("".join(c if c.isprintable() else " " for c in s).split())

def parse(body):
    """The request form as plain values, or a ValueError that says what is wrong."""
    parts = re.split(r"(?m)^### (.+?)\s*$", (body or "").replace("\r", ""))
    x = {k.strip().lower(): v for k, v in zip(parts[1::2], parts[2::2])}
    name, scope = clean(x.get("agent name", "")), clean(x.get("what it researches", ""))
    questions = [q for q in (clean(re.sub(r"^\s*(\d+[.)]|[-*])\s*", "", line)) for line in x.get("first questions", "").split("\n")) if q]
    if not 3 <= len(name) <= 40 or not re.fullmatch(r"[\w &/,'()+-]+", name): raise ValueError("The name needs 3 to 40 letters or numbers.")
    if not 20 <= len(scope) <= 400: raise ValueError("What it researches needs 20 to 400 characters.")
    if not 1 <= len(questions) <= 3 or not all(15 <= len(q) <= 300 for q in questions): raise ValueError("It needs one to three questions of 15 to 300 characters.")
    return {"name": name, "scope": scope, "questions": questions, "claude": clean(x.get("who works on it", "")).lower() != "qwen only"}

def taken(name): return any(x["name"].casefold() == name.casefold() for x in DOMAINS.values())

def save_domains(change):
    """Change the approved agents. Every running program picks this up by itself."""
    old = json.loads(store.ADDED.read_text()) if store.ADDED.exists() else {}
    change(old)
    tmp = store.ADDED.with_suffix(".new"); tmp.write_text(json.dumps(old, indent=1)); os.replace(tmp, store.ADDED)
    store.refresh()

def start_agent(r, by):
    x = json.loads(r["body"])
    if taken(x["name"]): raise ValueError("An agent with this name already exists.")
    if sum("request" in d for d in DOMAINS.values()) >= W["max_added"]: raise ValueError(f"The limit of {W['max_added']} added agents is reached.")
    d = "team-" + (re.sub(r"[^a-z0-9]+", "-", x["name"].lower()).strip("-") or str(r["number"]))
    if d in DOMAINS: d += f"-{r['number']}"
    save_domains(lambda all_: all_.update({d: x | {"request": r["number"], "off": False}}))
    with store.tx() as c:
        for q in x["questions"]: store.add_question(c, d, q, "start")
        c.execute("update requests set status='approved', decided_by=?, decided=?, domain=? where number=?", (by, time.time(), d, r["number"]))
        store.notice(f"agent-{d}", f"New agent started: {x['name']}", f"Approved by {by}.", 3, c)

def check_requests():
    issues, now = github("issues?state=all&sort=created&direction=desc&per_page=50")
    for i in issues:
        if "pull_request" in i or not str(i["title"]).startswith(TITLE): continue
        old = store.one("select * from requests where number=?", i["number"])
        if old and old["status"] not in ("waiting", "unclear", "closed"): continue
        if i["state"] == "closed" and (not old or old["status"] == "closed"): continue
        try: body, problem = json.dumps(parse(i["body"])), ""
        except ValueError as e: body, problem = json.dumps({"name": clean(str(i["title"])[len(TITLE):])[:40], "scope": "", "questions": [], "claude": True}), str(e)
        if not problem and taken(json.loads(body)["name"]): problem = "An agent with this name already exists."
        mark = hashlib.sha256(f"{i['body']}|{problem}".encode()).hexdigest()
        if not old or old["mark"] != mark or old["status"] == "closed":   # new, edited or reopened: an earlier reply was about something else
            store.run("insert into requests(number,author,body,mark,seen,status,problem) values(?,?,?,?,?,?,?) on conflict(number) do update set "
                      "body=excluded.body, mark=excluded.mark, seen=excluded.seen, status=excluded.status, problem=excluded.problem",
                      i["number"], str(i["user"]["login"]), body, mark, now, "unclear" if problem else "waiting", problem)
            if not problem and store.value("select count(*) from notices where key like 'request-%' and created>=?", store.midnight()) < 10:
                store.notice(f"request-{i['number']}-{mark[:8]}", f"New agent request: {json.loads(body)['name']}",
                             f"From {i['user']['login']}. Read it, then reply approve or reject: https://github.com/{W['repo']}/issues/{i['number']}", 4)
    answers()
    for i in issues:   # last, so that "approve and close" still counts as a yes
        if i["state"] == "closed": store.run("update requests set status='closed' where number=? and status in ('waiting','unclear')", i["number"])

def answers():
    """Replies from approvers. Everybody else's replies are ignored."""
    open_ = {r["number"]: r for r in store.rows("select * from requests where status in ('waiting','approved','stopped')")}
    if not open_: return
    since = datetime.fromtimestamp(min(r["decided"] or r["seen"] for r in open_.values()), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    allowed = {a.lower() for a in W["approvers"]}
    for c in reversed(github(f"issues/comments?since={since}&sort=created&direction=desc&per_page=100")[0]):
        r, by, word = open_.get(int(c["issue_url"].rsplit("/", 1)[1])), str(c["user"]["login"]), clean(c["body"] or "").lower().strip(" .!/")
        if not r or by.lower() not in allowed or when(c["created_at"]) <= (r["decided"] or r["seen"]): continue
        if r["status"] == "waiting" and word == "approve":
            try: start_agent(r, by)
            except ValueError as e: store.run("update requests set status='unclear', problem=? where number=?", str(e), r["number"])
        elif r["status"] == "waiting" and word == "reject":
            store.run("update requests set status='rejected', decided_by=?, decided=? where number=?", by, time.time(), r["number"])
        elif (r["status"], word) in (("approved", "stop"), ("stopped", "approve")):
            save_domains(lambda all_: all_[r["domain"]].update(off=word == "stop"))
            store.run("update requests set status=?, decided_by=?, decided=? where number=?", "stopped" if word == "stop" else "approved", by, when(c["created_at"]), r["number"])
        else: continue
        open_[r["number"]] = store.one("select * from requests where number=?", r["number"])

# ---------- the data ----------

def related():
    """Pairs of gaps from different domains that are about similar things, found by meaning in ChromaDB."""
    gaps = {f"gap-{g['id']}": g for g in store.rows("select g.id, g.domain, r.body from gaps g join records r on r.key='gap-'||g.id")}
    old = store.get("related")
    if (old and old["gaps"] == len(gaps)) or not chroma.on(): return old["pairs"] if old else []
    pairs = {}
    try:
        for g in gaps.values():
            near = [(score, o) for o, score in chroma.call("search", name=chroma.RECORDS, text=g["body"][:2000], domain="", limit=60)["found"] if o in gaps and gaps[o]["domain"] != g["domain"]]
            for score, o in sorted(near, reverse=True)[:2]:
                if score >= 0.45: pairs[tuple(sorted((g["id"], gaps[o]["id"])))] = round(score, 2)
    except chroma.ChromaError: return old["pairs"] if old else []
    out = [[a, b, s] for (a, b), s in pairs.items()]
    store.put("related", {"gaps": len(gaps), "pairs": out})
    return out

def server(n):
    try: return health.measure(n)
    except Exception as e: print(f"health: {type(e).__name__}: {e}"[:300], flush=True)   # the rest of the data still goes out

def snapshot():
    n, all_ = time.time(), {"gaps": [], "rounds": [], "notes": [], "pages": []}
    for d in DOMAINS:
        x = dashboard.details(d)
        for g in x["gaps"]:
            for k in ("proof", "proof_against"): g[k] = [q | {"quote": q["quote"][:300]} for q in g[k][:6]]
        for k, most in (("gaps", 100), ("rounds", 8), ("notes", 12), ("pages", 8)): all_[k] += [i | {"d": d} for i in x[k][:most]]
    requests = [{k: r[k] for k in ("number", "author", "status", "problem", "decided_by", "seen")} | json.loads(r["body"]) for r in store.rows("select * from requests order by number desc limit 20")]
    return {"now": n, "claude": dashboard.claude(n), "model": dashboard.model(n, None), "domains": dashboard.domains(n), "related": related(),
            "server": server(n), "requests": requests, "approvers": W["approvers"], **all_}

def private():
    """Words that must never leave this machine."""
    topic = store.HOME / "ntfy_topic"
    return [w for w in (str(Path.home()), os.uname().nodename, topic.read_text().strip() if topic.exists() else "") if len(w) > 5]

def publish():
    data = json.dumps(snapshot(), ensure_ascii=False, separators=(",", ":"))
    if any(w in data for w in private()): raise RuntimeError("The data contains something private, so it was not sent.")
    with tempfile.TemporaryDirectory() as t:   # one commit that replaces the last, so old copies do not pile up
        (Path(t) / "data.json").write_text(data)
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")} | {"GIT_SSH_COMMAND": f"ssh -i {KEY} -o IdentitiesOnly=yes -o BatchMode=yes -o ConnectTimeout=20 "
               f"-o StrictHostKeyChecking=yes -o UserKnownHostsFile={store.HOME / 'website_hosts'}", "GIT_CONFIG_GLOBAL": "/dev/null"}
        for a in (["init", "-q", "-b", "data"], ["add", "data.json"], ["-c", "user.name=Research agents", "-c", "user.email=agents@localhost", "commit", "-q", "-m", "Latest data"],
                  ["push", "-q", "--force", W.get("push") or f"git@github.com:{W['repo']}.git", "data"]):
            r = subprocess.run(["git", *a], cwd=t, env=env, capture_output=True, text=True, timeout=120)
            if r.returncode: raise RuntimeError("The website's data could not be sent: " + r.stderr[-200:])

def serve(once=False):
    lock = open(store.HOME / "website.lock", "w")
    try: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError: raise SystemExit("The website updater is already running.")
    good = time.time()
    while True:
        store.refresh()
        for work in (check_requests, publish):   # one failing never stops the other
            try: work()
            except Exception as e:
                print(f"{work.__name__}: {type(e).__name__}: {e}"[:300], flush=True)
                if once: raise
            else:
                if work is publish: good = time.time()
        if time.time() - good > 3 * 3600: store.notice(f"website-{store.midnight():.0f}", "The website is not updating", "It keeps trying by itself.", 3)
        if once: return
        time.sleep(W["minutes"] * 60)
