"""Free stand-in for Claude Code, for tests and rehearsals. Everything it returns is invented."""
import json, os, sys, time
from . import store, tools

def main(role, domain, round_id):
    data = json.load(sys.stdin)
    f = store.HOME / "standin_mode"
    mode = f.read_text().strip() if f.exists() else ""
    if mode == "slow": time.sleep(60)
    if mode == "fail": sys.exit("something broke")
    if mode == "limit": sys.exit("You've hit your usage limit")
    if mode.startswith("pause:"): time.sleep(float(mode[6:]))
    if role in ("research", "checker"):
        tag = round_id.replace("/", "-")
        quotes = [f"INVENTED: operators in {domain} lose time on task {tag} number {n} every week." for n in (1, 2)]
        urls = [f"https://{tag}-{n}.example-{n}.com/report" for n in (1, 2)]
        for u, q in zip(urls, quotes):
            store.run("insert or ignore into pages values(?,?,?,?)", round_id, u, f"Intro text.\n{q}\nMore text.", time.time())
        findings = [dict(claim=f"Claim {n}", quote=q, url=u, published="2026") for n, (q, u) in enumerate(zip(quotes, urls))]
    if role == "research":
        for n in data.get("collected_notes", [])[:1]: findings.append(n | {"claim": "Checked note", "published": ""})
        other = next((d for d in store.DOMAINS if d != domain), domain)
        tools.ask_database(domain, round_id, f"What does {other} know about {tag}?", other)
        findings.append(dict(claim="Made up", quote="This sentence is not on the page at all, so it must be dropped.", url=urls[0], published=""))
        return dict(findings=findings, next_questions=[f"Follow-up question from {tag}?"], gaps=[dict(existing_id=0, title=f"Gap {tag}",
            who="Operators", problem="Lost time", solutions="Tool A misses this", why_open="Cost", evidence=[0, 1, 2], market="$1B", market_evidence=2)])
    if role == "checker":
        return dict(verdict="supported", against="Tool A may add this.", findings=[], scores=dict(pain=4, proof=3, market=2, competition=3, feasibility=4))
    if role == "database": return dict(summary=f"Summary of {round_id}", open_questions=[])
    if role == "answer": return dict(answer="See records", record_ids=[r["id"] for r in data["records"]][:1])
    if role == "main":
        return dict(note="Going well.", drop=[], questions=[dict(domain=d, text=f"Main question {int(time.time())} for {d}?") for d in store.DOMAINS])
    return dict(overview="INVENTED rehearsal data.", cross_domain="None proven.")

if __name__ == "__main__":
    print(json.dumps({"is_error": False, "structured_output": main(*sys.argv[1:4])}))
