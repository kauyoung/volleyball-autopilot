"""Small, read-only snapshot for chat monitoring. Never connects to Resolve or uploads.

    python3 workflow-status.py            -> ONE line (2026-12-17, the owner: fewer tokens per check-in):
        ACT: <what Claude must do now>  |  DONE: <final line>  |  OK: <last line> -- next check in N min
    python3 workflow-status.py --json [--details]   -> the older JSON snapshot
N = 10 until the first export starts, then 30 (the owner 2026-12-17)."""
import argparse
from collections import deque
import datetime as dt
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def tail(path, count=1):
    try:
        with path.open(encoding="utf-8", errors="replace") as f:
            return list(deque(f, maxlen=count))
    except OSError:
        return []


def load(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def snapshot(root=ROOT, details=False):
    runs = {}
    for label, status, result in [
        ("match", "run-match-status.txt", "run-match-result.json"),
        ("tournament", "tournament-status.txt", "tournament-result.json"),
    ]:
        path = root / status
        lines = tail(path)
        if not lines:
            continue
        data = load(root / result)
        item = {"status": lines[-1].strip()[:500],
                "updated": dt.datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat(timespec="seconds")}
        # Keep the run date: an old STOPPED line must not be mistaken for a current failure.
        try:
            with path.open(encoding="utf-8", errors="replace") as f:
                item["started"] = next(f, "").strip()[:600]
        except OSError:
            pass
        if label == "tournament":
            item["matches"] = [{k: m[k] for k in ("n", "team2", "export_state", "eta", "upload", "flags") if m.get(k) is not None}
                               for m in data.get("matches", [])]
        else:
            item.update({k: data[k] for k in ("eta_iso", "eta_how", "export_ok", "upload") if data.get(k)})
            try:
                with (root / "run-summary.txt").open(encoding="utf-8", errors="replace") as f:
                    flags = [line.strip()[:300] for line in f if line.startswith("FLAG") or "***" in line]
                if flags:
                    item["flags"] = flags[:12]
            except OSError:
                pass
        if details:
            item["recent"] = [s.strip()[:600] for s in tail(path, 8)]
        runs[label] = item
    runs["resolve_watch"] = "".join(tail(root / "resolve-watch.txt")).strip()[:200]
    return runs


def verdict(root=ROOT):
    """one line for the watchdog: what (if anything) needs Claude now"""
    today = dt.date.today().isoformat()
    best = None
    for name in ("run-match-status.txt", "tournament-status.txt"):
        p = root / name
        try:
            first = next(p.open(encoding="utf-8", errors="replace"), "")
        except OSError:
            continue
        if name == "run-match-status.txt" and "--hold-export" in first:
            continue                                # a tournament's per-match build - the tournament file speaks for it
        if f"[run date {today}]" in first or dt.date.fromtimestamp(p.stat().st_mtime).isoformat() == today:
            if best is None or p.stat().st_mtime > best.stat().st_mtime:
                best = p
    if best is None:
        return "OK: no run today yet -- next check in 10 min"
    try:
        lines = [l.rstrip() for l in best.open(encoding="utf-8", errors="replace")]
    except OSError:
        return "ACT: status file unreadable: " + best.name
    txt = "\n".join(lines)
    last = lines[-1] if lines else ""
    one_shot = "--one-shot" in (lines[0] if lines else "")
    rw = "".join(tail(root / "resolve-watch.txt")).strip()
    for l in lines[-3:]:                            # a one-shot that restarted itself has later lines - not "stopped"
        if ("STOPPED" in l and "rerun" in l) or l[9:].startswith(("RUN STOPPED", "TOURNAMENT STOPPED")):
            return "ACT: run stopped - " + l[:400]
    if any(k in rw for k in ("GONE", "FROZEN", "DIALOG OPEN")):
        return "ACT: Resolve - " + rw[:300]
    for l in lines:
        if "ZOOM CHECK READY match" in l:
            n = l.split("ZOOM CHECK READY match", 1)[1].split(":")[0].strip()
            if not (root / f"zoom-asked-{n}.txt").exists():
                return "ACT: send the framing preview - " + l[9:300]
    bad = [l for l in lines if "iPhone: ***" in l or "NOT ENOUGH SPACE" in l]
    if bad:
        return "ACT: tell the owner - " + bad[-1][9:400]
    if "UPLOAD HELD" in last:
        return "ACT: " + last[9:400]
    sent = root / "approval-sent.txt"               # Claude writes it right after sending a kit
    if not one_shot:
        for l in reversed(lines):
            if "READY FOR APPROVAL" in l:
                try:
                    h, m, s_ = (int(x) for x in l[:8].split(":"))
                    t_ready = dt.datetime.now().replace(hour=h, minute=m, second=s_, microsecond=0).timestamp()
                except ValueError:
                    t_ready = 0
                if not (sent.exists() and sent.stat().st_mtime >= t_ready - 1):
                    return "ACT: approval kit ready (send it, then write approval-sent.txt) - " + l[9:200]
                break
    if "WAITING" in last:
        try:
            h, m, s_ = (int(x) for x in last[:8].split(":"))
            age = (dt.datetime.now() - dt.datetime.now().replace(hour=h, minute=m, second=s_)).total_seconds() / 60
            if age > 30:
                return "ACT: still waiting after 30+ min - " + last[9:300]
        except ValueError:
            pass
    if any(k in last for k in ("RUN DONE", "TOURNAMENT EXPORTS DONE")):
        return "DONE: " + last[9:600]
    exporting = any(k in txt for k in ("EXPORT STARTED", "export: EXPORT", "EXPORT RUNNING"))
    return f"OK: {last[9:160]} -- next check in {30 if exporting else 10} min"


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--json", action="store_true", help="the older JSON snapshot")
    ap.add_argument("--details", action="store_true", help="Include eight recent status lines per run (with --json)")
    args = ap.parse_args()
    if args.json or args.details:
        print(json.dumps(snapshot(details=args.details), ensure_ascii=False, separators=(",", ":")))
    else:
        print(verdict())


if __name__ == "__main__":
    main()
