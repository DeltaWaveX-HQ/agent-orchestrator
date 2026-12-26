"""Settings and SQLite storage. Everything needed to resume after a crash is in here."""
import hashlib, json, os, re, sqlite3, time, tomllib
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOME = Path(os.environ.get("ORCH_HOME", ROOT / "data"))
CONFIG = Path(os.environ.get("ORCH_CONFIG", ROOT / "config.toml"))
CFG = tomllib.loads(CONFIG.read_text())
ADDED = HOME / "domains.json"   # agents approved on the website

class Domains(dict):
    """Agents can be added while other threads are going through the list, so every pass uses its own copy."""
    def __iter__(self): return iter(list(self.keys()))
    def items(self): return list(super().items())
    def values(self): return list(super().values())

DOMAINS, _added = Domains(CFG["domains"]), None

def refresh():
    """Pick up agents that were approved, stopped or started again since the last look."""
    global _added
    stamp = ADDED.stat().st_mtime_ns if ADDED.exists() else None
    if stamp == _added: return
    for d, x in (json.loads(ADDED.read_text()) if stamp else {}).items():
        if d not in CFG["domains"]: DOMAINS[d] = x
    _added = stamp

def active(d, claude=False):
    """Whether a domain is worked on at all, or by Claude. Added ones can be stopped, or left to the open model."""
    x = DOMAINS[d]
    return not x.get("off") and (not claude or x.get("claude", True))

refresh()

SCHEMA = """
create table if not exists settings(k text primary key, v text);
create table if not exists questions(id integer primary key, domain text, text text, source text,
  status text default 'queued', created real, unique(domain, text));
create table if not exists rounds(id text primary key, domain text, question_id int, status text default 'running',
  attempts int default 0, not_before real default 0, research text, checked text, summary text, error text,
  started real, finished real);
create table if not exists pages(round_id text, url text, text text, fetched real, primary key(round_id, url));
create table if not exists records(id integer primary key, key text unique, kind text, domain text, round_id text,
  title text, body text, url text, quote text, published text, created real, synced real);
create virtual table if not exists records_fts using fts5(title, body, quote);
create table if not exists gaps(id integer primary key, domain text, title text, body text, status text,
  score int, round_id text, created real, attempts int default 0, not_before real default 0, unique(domain, title));
create table if not exists calls(ts real, role text, domain text, ok int, seconds real,
  round_id text, about text);
create table if not exists notices(id integer primary key, key text unique, priority int, title text, body text,
  created real, sent real);
create table if not exists events(ts real, text text);
create table if not exists links(id integer primary key, question_id int, domain text, url text, status text default 'new',
  read real, unique(question_id, url));
create table if not exists notes(id integer primary key, key text unique, domain text, question_id int, claim text, quote text,
  url text, status text default 'new', round_id text, created real, in_chroma real);
create table if not exists requests(number integer primary key, author text, body text, mark text, seen real, status text,
  problem text, decided_by text, decided real, domain text);
"""

def connect():
    HOME.mkdir(parents=True, exist_ok=True, mode=0o700)
    c = sqlite3.connect(HOME / "orchestrator.db", timeout=30, isolation_level=None)
    c.row_factory = sqlite3.Row
    return c

def init():
    c = connect()
    c.execute("pragma journal_mode=wal")
    c.executescript(SCHEMA)
    for table, col in (("calls", "round_id text"), ("calls", "about text"), ("records", "in_chroma real"), ("questions", "searched real")):
        try: c.execute(f"alter table {table} add column {col}")   # databases made by older versions
        except sqlite3.OperationalError: pass
    c.close()

@contextmanager
def tx():
    """All changes inside succeed together, or none do."""
    c = connect()
    try:
        c.execute("begin immediate")
        yield c
        c.execute("commit")
    except BaseException:
        if c.in_transaction: c.execute("rollback")
        raise
    finally:
        c.close()

def rows(sql, *a):
    c = connect()
    try: return [dict(r) for r in c.execute(sql, a)]
    finally: c.close()

def one(sql, *a):
    r = rows(sql, *a)
    return r[0] if r else None

def value(sql, *a):
    r = one(sql, *a)
    return next(iter(r.values())) if r else None

def run(sql, *a):
    with tx() as c: return c.execute(sql, a).rowcount

def get(k, default=None):
    v = value("select v from settings where k=?", k)
    return default if v is None else json.loads(v)

def put(k, v, c=None):
    sql = "insert into settings values(?,?) on conflict(k) do update set v=excluded.v"
    c.execute(sql, (k, json.dumps(v))) if c else run(sql, k, json.dumps(v))

def event(text):
    run("insert into events values(?,?)", time.time(), text[:500])

def notice(key, title, body, priority=3, c=None):
    """Queue a phone message. The key makes sure the same message is never queued twice."""
    sql = "insert or ignore into notices(key,priority,title,body,created) values(?,?,?,?,?)"
    a = (key, priority, title[:120], body[:1500], time.time())
    c.execute(sql, a) if c else run(sql, *a)

def midnight():
    t = time.localtime()
    return time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))

def calls_today():
    return value("select count(*) from calls where ts>=?", midnight())

def call_limit():
    """The daily limit, plus any extra you allowed for today only with the round command."""
    return CFG["limits"]["calls_per_day"] + get(f"extra:{midnight():.0f}", 0)

def add_question(c, domain, text, source):
    text = " ".join(str(text).split())[:400]
    waiting = c.execute("select count(*) from questions where domain=? and status='queued'", (domain,)).fetchone()[0]
    if domain not in DOMAINS or len(text) < 10 or waiting >= CFG["limits"]["queue_per_domain"]: return 0
    return c.execute("insert or ignore into questions(domain,text,source,created) values(?,?,?,?)",
                     (domain, text, source, time.time())).rowcount

def record_key(*parts):
    return hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()[:20]

def add_record(c, key, kind, domain, round_id, title, body, url="", quote="", published=""):
    cur = c.execute("insert or ignore into records(key,kind,domain,round_id,title,body,url,quote,published,created) "
                    "values(?,?,?,?,?,?,?,?,?,?)",
                    (key, kind, domain, round_id, title[:300], body[:6000], url, quote[:1000], published[:40], time.time()))
    if cur.rowcount:
        c.execute("insert into records_fts(rowid,title,body,quote) values(?,?,?,?)", (cur.lastrowid, title, body, quote))

COMMON = set("the and for with that this what which where when who why how are was were from into about have has not "
             "their they them than then more most many does did can could would should any all our your its".split())

def search(text, domain=None, limit=8):
    """Search by meaning in ChromaDB, or by words when ChromaDB is off or unreachable."""
    from . import chroma
    if chroma.on():
        try:
            keys = chroma.search(text, domain, limit)
            found = {r["key"]: r for r in rows("select key,id,kind,domain,title,body,url,quote,published from records where key in "
                                               f"({','.join('?' * len(keys))})", *keys)}
            return [found[k] for k in keys if k in found]
        except chroma.ChromaError as e: event(f"Searched by words instead: {e}")
    return search_local(text, domain, limit)

def search_local(text, domain=None, limit=8):
    words = [w for w in dict.fromkeys(re.findall(r"[^\W_]{3,}", text.lower())) if w not in COMMON][:24]
    if not words: return []
    return rows("select r.id,r.kind,r.domain,r.title,r.body,r.url,r.quote,r.published from records_fts f join records r "
                "on r.id=f.rowid where records_fts match ? and (? is null or r.domain=?) order by bm25(records_fts) limit ?",
                " OR ".join(f'"{w}"' for w in words), domain, domain, limit)
