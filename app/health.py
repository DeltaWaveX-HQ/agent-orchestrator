"""How the server itself is doing: processor, memory, disk, network and each program. Linux only.

Linux counts work since the start, so every percentage is an average since the last measurement."""
import shutil, subprocess, time
from pathlib import Path
from . import store

PROC, CGROUP = Path("/proc"), Path("/sys/fs/cgroup")
PROGRAMS = {"reader-model": ("Qwen 4B", "The open model that reads web pages"), "reader-search": ("Search", "Finds web pages for Qwen"),
            "reader": ("Reader", "Picks pages and saves Qwen's notes"), "orchestrator": ("Orchestrator", "Plans the work and runs Claude's agents"),
            "chroma": ("ChromaDB", "Finds similar notes and gaps by meaning"), "dashboard": ("Private page", "Shows everything to the owners"),
            "website": ("Website updater", "Sends data here and starts approved agents")}

def programs():
    """What systemd knows about each program, by name."""
    r = subprocess.run(["systemctl", "--user", "show", *PROGRAMS, "-p", "Id,ActiveState,CPUUsageNSec,ActiveEnterTimestampMonotonic,NRestarts,ControlGroup"],
                       capture_output=True, text=True, timeout=20)
    blocks = [dict(l.split("=", 1) for l in b.splitlines() if "=" in l) for b in r.stdout.split("\n\n")]
    return {b["Id"].removesuffix(".service"): b for b in blocks if "Id" in b}

def memory(group):
    """Bytes a program really holds. Copies of files that Linux keeps only for speed are left out."""
    try: stat = dict(l.split() for l in (CGROUP / group.strip("/") / "memory.stat").read_text().splitlines())
    except (OSError, ValueError): return None
    return int(stat["anon"]) + int(stat.get("shmem", 0)) + int(stat.get("kernel", 0))

def measure(n):
    if not (PROC / "stat").exists(): return None
    old = store.get("server") or {}
    if old and 0 <= n - old["at"] < 20: return old["out"]   # too soon for a fair average
    lines = (PROC / "stat").read_text().splitlines()
    cpu, cores = [int(x) for x in lines[0].split()[1:9]], sum(l[:3] == "cpu" and l[3].isdigit() for l in lines)
    mem = {k: int(v.split()[0]) * 1024 for k, v in (l.split(":") for l in (PROC / "meminfo").read_text().splitlines())}
    net = [l.split(":")[1].split() for l in (PROC / "net/dev").read_text().splitlines() if ":" in l and l.split(":")[0].strip() != "lo"]
    disk, units = shutil.disk_usage(store.HOME), programs()
    count = {"total": sum(cpu), "idle": cpu[3] + cpu[4], "down": sum(int(x[0]) for x in net), "up": sum(int(x[8]) for x in net)}
    count |= {f"cpu:{u}": int(b["CPUUsageNSec"]) for u, b in units.items() if b.get("CPUUsageNSec", "").isdigit()}
    before, passed = old.get("count", {}), n - old.get("at", n)
    def grew(k):   # None after a restart, when counting starts again
        return count[k] - before[k] if passed > 0 and k in before and count.get(k, -1) >= before[k] else None
    total, idle = grew("total"), grew("idle")
    busy = round(100 * (1 - idle / total), 1) if total and idle is not None else None
    used = mem["MemTotal"] - mem["MemAvailable"]
    rate = lambda k: None if grew(k) is None else round(grew(k) / passed)
    def program(u, name, about):
        b = units.get(u, {}); on, work = b.get("ActiveState") == "active", grew(f"cpu:{u}")
        return {"name": name, "about": about, "on": on, "cpu": round(work / 1e7 / passed / cores, 1) if on and work is not None else None, "memory": memory(b.get("ControlGroup", "")) if on else None,
                "since": n - time.monotonic() + int(b["ActiveEnterTimestampMonotonic"]) / 1e6 if on else None, "restarts": int(b.get("NRestarts") or 0)}
    history = [h for h in old.get("out", {}).get("history", []) if n - h[0] < 24 * 3600]
    if busy is not None: history.append([round(n), busy, round(100 * used / mem["MemTotal"], 1)])
    out = {"at": n, "cores": cores, "cpu": busy, "load": float((PROC / "loadavg").read_text().split()[0]),
           "memory": {"used": used, "total": mem["MemTotal"]}, "disk": {"used": disk.total - disk.free, "total": disk.total},
           "net": {"down": rate("down"), "up": rate("up")}, "started": round(n - float((PROC / "uptime").read_text().split()[0])),
           "programs": [program(u, *x) for u, x in PROGRAMS.items()], "history": history}
    store.put("server", {"at": n, "count": count, "out": out})
    return out
