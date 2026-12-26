"""ChromaDB: free search by meaning, on this machine only. The SQLite database stays the exact record.

`python -m app.chroma` runs the small service that holds ChromaDB (it needs the chromadb package). Everything else in
this file only talks to that service, so the rest of the project still needs nothing but Python."""
import http.server, json, os, time, urllib.error, urllib.request
from . import store

C = store.CFG["chroma"]
RECORDS, NOTES = "records", "notes"   # reviewed by Claude, and collected by the reader but not reviewed

class ChromaError(Exception): pass

def on(): return C["on"]

def call(path, **body):
    q = urllib.request.Request(f"{C['url']}/{path}", data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(q, timeout=60) as r: return json.loads(r.read())
    except urllib.error.HTTPError as e: raise ChromaError(f"ChromaDB error {e.code}: {e.read(300).decode('utf-8', 'replace')}")
    except (OSError, ValueError) as e: raise ChromaError(f"ChromaDB not reachable: {type(e).__name__}")

def text(r): return "\n".join(dict.fromkeys(filter(None, (r["title"], r["body"], r["quote"]))))

def sync():
    """Send records that are not in ChromaDB yet. Safe to repeat: the same id replaces itself."""
    sent = 0
    while part := store.rows("select * from records where in_chroma is null order by id limit 50"):
        call("save", name=RECORDS, items=[{"id": r["key"], "text": text(r), "about": {k: r[k] or "" for k in ("domain", "kind", "url", "published")}
                                           | {"round": r["round_id"] or "", "created": int(r["created"])}} for r in part])
        store.run(f"update records set in_chroma=? where id in ({','.join('?' * len(part))})", time.time(), *[r["id"] for r in part])
        sent += len(part)
    return sent

def search(text, domain, limit):
    """Returns record keys, best first."""
    return [k for k, score in call("search", name=RECORDS, text=text[:2000], domain=domain or "", limit=limit)["found"] if score >= C["min_match"]]

# ---------- the service ----------

def serve():
    import chromadb
    from chromadb.config import Settings
    from chromadb.utils.embedding_functions.onnx_mini_lm_l6_v2 import ONNXMiniLM_L6_V2
    os.umask(0o077)
    embed = ONNXMiniLM_L6_V2()   # a small, free language model that turns text into numbers
    db = chromadb.PersistentClient(str(store.HOME / "chroma"), Settings(anonymized_telemetry=False))
    box = {n: db.get_or_create_collection(n, embedding_function=embed, configuration={"hnsw": {"space": "cosine"}}) for n in (RECORDS, NOTES)}

    def save(name, items):
        box[name].upsert(ids=[i["id"] for i in items], documents=[i["text"] for i in items], metadatas=[i["about"] for i in items])
        return {"saved": len(items)}
    def find(name, text, domain, limit):
        r = box[name].query(query_texts=[text], n_results=limit, include=["distances"], **({"where": {"domain": domain}} if domain else {}))
        return {"found": [[k, 1 - d] for k, d in zip(r["ids"][0], r["distances"][0])]}
    def ids(name, domain=""):
        return {"ids": box[name].get(include=[], **({"where": {"domain": domain}} if domain else {}))["ids"]}
    def read(name, wanted):
        r = box[name].get(ids=wanted, include=["documents", "metadatas"])
        return {"items": [{"id": i, "text": t, "about": m} for i, t, m in zip(r["ids"], r["documents"], r["metadatas"])]}
    does = {"save": save, "search": find, "ids": ids, "read": read}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            try:
                # A web page in a browser on this machine cannot send this type without asking first.
                if self.headers.get("Content-Type") != "application/json": raise ValueError("JSON only")
                out, code = does[self.path.strip("/")](**json.loads(self.rfile.read(int(self.headers["Content-Length"])))), 200
            except Exception as e: out, code = {"error": f"{type(e).__name__}: {e}"[:300]}, 400
            self.send_response(code); self.end_headers(); self.wfile.write(json.dumps(out).encode())
        def log_message(self, *a): pass

    embed(["ready"])   # loads the language model now, not at the first search
    host, port = C["url"].removeprefix("http://").split(":")
    http.server.HTTPServer((host, int(port)), Handler).serve_forever()   # one request at a time keeps memory low

if __name__ == "__main__":
    serve()
