"""Pinecone: search by meaning, one namespace per domain. The local database stays the exact record."""
import json, subprocess, sys, time, urllib.error, urllib.request
from . import store

SERVICE, VERSION = "agent-orchestrator-pinecone", "2026-10"
P = store.CFG["pinecone"]

class PineconeError(Exception): pass

def key(kind):
    """Mac keychain first, then a private file (used on the server). Searching prefers the read-only key."""
    for k in ([kind, "write"] if kind == "read" else [kind]):
        f = store.HOME / f"pinecone_{k}_key"
        if f.exists(): return f.read_text().strip()
        if sys.platform == "darwin" and P["api"].startswith("https"):
            r = subprocess.run(["/usr/bin/security", "find-generic-password", "-s", SERVICE, "-a", k, "-w"], capture_output=True, text=True)
            if r.returncode == 0 and r.stdout.strip(): return r.stdout.strip()
    return ""

def call(kind, method, url, body=None):
    k = key(kind)
    if not k: raise PineconeError("No Pinecone key saved")
    q = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body is not None else None,
        headers={"Api-Key": k, "Content-Type": "application/json", "X-Pinecone-Api-Version": VERSION})
    try:
        with urllib.request.urlopen(q, timeout=30) as r: return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e: raise PineconeError(f"Pinecone error {e.code}: {e.read(300).decode('utf-8', 'replace')}")
    except (OSError, ValueError) as e: raise PineconeError(f"Pinecone not reachable: {type(e).__name__}")

def on(): return bool(store.get("pinecone_host"))
def base(): h = store.get("pinecone_host"); return h if h.startswith("http") else f"https://{h}"

def setup():
    """Create the index once, wait until it is ready, and remember its address."""
    url = f"{P['api']}/indexes"
    names = [i["name"] for i in call("write", "GET", url).get("indexes") or []]
    if P["index"] not in names:
        call("write", "POST", url, {"name": P["index"],
            "deployment": {"deployment_type": "managed", "cloud": "aws", "region": "us-east-1"},
            "schema": {"fields": {"text": {"type": "string", "embed": {"model": "llama-text-embed-v2"}}}}})
    for _ in range(60):
        i = call("write", "GET", f"{url}/{P['index']}")
        if (i.get("status") or {}).get("ready"):
            store.put("pinecone_host", i["host"]); return i["host"]
        time.sleep(2)
    raise PineconeError("The index was not ready after two minutes")

def sync():
    """Send records that are not in Pinecone yet. Safe to repeat: the same id replaces itself."""
    sent = 0
    for d in store.DOMAINS:
        while part := store.rows("select * from records where synced is null and domain=? order by id limit 50", d):
            call("write", "POST", f"{base()}/namespaces/{d}/documents/upsert", {"documents": [
                {"_id": r["key"], "text": "\n".join(dict.fromkeys(filter(None, (r["title"], r["body"], r["quote"])))), "kind": r["kind"],
                 "url": r["url"], "published": r["published"], "round": r["round_id"], "created": int(r["created"])} for r in part]})
            store.run(f"update records set synced=? where id in ({','.join('?' * len(part))})", time.time(), *[r["id"] for r in part])
            sent += len(part)
    return sent

def search(text, domain, limit):
    """Returns record keys, best first."""
    hits = []
    for d in [domain] if domain else store.DOMAINS:
        r = call("read", "POST", f"{base()}/namespaces/{d}/documents/search",
                 {"top_k": limit, "score_by": [{"type": "embed", "fields": ["text"], "query": text[:2000]}], "include_fields": ["kind"]})
        hits += [(m.get("_score", m.get("score", 0)), m["_id"]) for m in r.get("matches", [])]
    return [k for score, k in sorted(hits, reverse=True)[:limit] if score >= P["min_match"]]
