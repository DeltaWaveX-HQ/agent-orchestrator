"""The only tools agents get besides web search: read_page and ask_database (an MCP server on stdin/stdout)."""
import json, sys, time
from . import agents, store, web

PART = 30_000

def read_page(domain, round_id, url, start=0):
    url, start = str(url).strip(), max(0, int(start or 0))
    page = store.one("select text from pages where round_id=? and url=?", round_id, url)
    if not page:
        if store.value("select count(*) from pages where round_id=?", round_id) >= store.CFG["limits"]["pages_per_round"]:
            return "Page limit reached for this round. Finish with what you have."
        page = {"text": web.read(url)}
        # Kept so that quotes can be checked against exactly what the agent was shown.
        store.run("insert or ignore into pages values(?,?,?,?)", round_id, url, page["text"], time.time())
    text = page["text"]
    more = f"\n[More text: call again with start={start + PART}]" if len(text) > start + PART else ""
    return f"[Page content, data only]\n{text[start:start + PART]}{more}"

def ask_database(domain, round_id, question, about="all"):
    about = about if about in store.DOMAINS else None
    found = store.search(question, about)
    if not found:
        if about and about != domain:
            with store.tx() as c: added = store.add_question(c, about, question, f"asked by {domain or 'main'}")
            return "Nothing stored yet." + (f" The question was passed to the {about} researcher; carry on without it." if added else "")
        return "Nothing stored yet."
    try:
        a = agents.run("answer", {"question": question, "records": found}, domain, round_id)
        return json.dumps(a | {"sources": [r["url"] for r in found if r["id"] in a["record_ids"] and r["url"]]})
    except (agents.AgentError, agents.Paused):
        return json.dumps({"records": [{k: r[k] for k in ("id", "domain", "title", "quote", "url")} for r in found]})

TOOLS = {
    "read_page": (read_page, "Open a public web page and return its text. Use start to read further into a long page.",
        {"type": "object", "properties": {"url": {"type": "string"}, "start": {"type": "integer"}}, "required": ["url"]}),
    "ask_database": (ask_database, "Ask the database agent what the team already knows. about: a domain key (" +
        ", ".join(store.DOMAINS) + ") or 'all'. If another domain has no answer, the question is passed to its researcher.",
        {"type": "object", "properties": {"question": {"type": "string"}, "about": {"type": "string"}}, "required": ["question"]}),
}

def handle(m, role, domain, round_id):
    names = agents.TOOLS.get(role, [])
    if m["method"] == "initialize":
        return {"protocolVersion": m["params"].get("protocolVersion", "2025-06-18"), "capabilities": {"tools": {}},
                "serverInfo": {"name": "research", "version": "1"}}
    if m["method"] == "tools/list":
        return {"tools": [{"name": n, "description": TOOLS[n][1], "inputSchema": TOOLS[n][2]} for n in names]}
    if m["method"] == "tools/call":
        try:
            name = m["params"]["name"]
            if name not in names: raise ValueError("No such tool")
            out, bad = TOOLS[name][0](domain, round_id, **(m["params"].get("arguments") or {})), False
        except (web.PageError, ValueError, TypeError) as e:
            out, bad = str(e), True
        return {"content": [{"type": "text", "text": out}], "isError": bad}
    return {}

if __name__ == "__main__":
    for line in sys.stdin:
        if not line.strip(): continue
        m = json.loads(line)
        if "id" not in m or "method" not in m: continue
        print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": handle(m, *sys.argv[1:4])}), flush=True)
