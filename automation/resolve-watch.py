"""
Resolve freeze watchdog (2026-10-03).

Started (detached, no window) by prepare-match.py setup. Every 20 s it asks
Windows whether Resolve.exe is "Not Responding" and writes one status line to
resolve-watch.txt next to this script:

    2026-10-03 14:05:20 OK
    2026-10-03 14:07:40 FROZEN for 140 s (since 14:05:20)
    2026-10-03 14:09:00 GONE (Resolve not running)

Claude reads that file from its own sandbox, which works even when Resolve (and
the Resolve tools) are stuck — so a freeze is reported to the owner at once instead
of after repeated timeouts. A frozen Resolve is never killed automatically.
One copy at a time (resolve-watch.pid); stops after 8 hours or when Resolve has
been closed for 15 minutes.
"""
import os, subprocess, sys, time

if os.name == "nt" and not getattr(subprocess.Popen, "_no_window", False):
    class _NoWindowPopen(subprocess.Popen):
        _no_window = True
        def __init__(self, *a, **k):
            k.setdefault("creationflags", 0x08000000)   # CREATE_NO_WINDOW
            super().__init__(*a, **k)
    subprocess.Popen = _NoWindowPopen

WORK = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(WORK, "resolve-watch.txt")
PID = os.path.join(WORK, "resolve-watch.pid")
FROZEN_AFTER = 45          # seconds of "Not Responding" before calling it frozen


def other_copy_running():
    try:
        pid = int(open(PID).read().strip())
    except Exception:
        return False
    if pid == os.getpid():
        return False
    r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], capture_output=True, text=True)
    return "python" in r.stdout.lower()


def status():
    r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq Resolve.exe", "/V", "/FO", "CSV", "/NH"],
                       capture_output=True, text=True, timeout=30)
    line = next((l for l in r.stdout.splitlines() if l.lower().startswith('"resolve.exe"')), None)
    if not line:
        return "GONE"
    return "HUNG" if "not responding" in line.lower() else "OK"


def write(msg):
    with open(OUT, "w", encoding="utf-8") as f:
        f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")


def _alert(kind, msg):
    """2026-11-22 (#1): GONE/FROZEN during a run -> sound + PC pop-up + phone push (once per change)"""
    try:
        os.environ.pop("VB_ALERT_PARENT", None)
        sys.path.insert(0, WORK)
        import alert as al
        if al.run_active():
            al.alert("Resolve " + kind, msg + " - a volleyball run is in progress; it restarts Resolve by itself when"
                     " it's gone (a frozen Resolve is never killed - wait, or close it yourself).",
                     key="resolve " + kind + time.strftime(" %H"))
    except Exception:
        pass


SAVE_WORDS = ("save current project", "save project", "create new project")   # Resolve 21: the box is titled "Create New Project"
DIALOG_ALERT_S = 120


def dialogs():
    """2026-11-22 (one-shot test, the owner: "it was waiting around doing nothing"): Resolve's own pop-up boxes (an owned
    window or one not titled 'DaVinci Resolve ...'). A modal box blocks every scripting call with no error, so the run
    just sits. -> [(hwnd, title)]"""
    import ctypes, ctypes.wintypes as wt
    u = ctypes.windll.user32
    r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq Resolve.exe", "/FO", "CSV", "/NH"], capture_output=True, text=True)
    pids = {int(x.split('","')[1]) for x in r.stdout.strip().splitlines() if x.startswith('"Resolve.exe"')}
    out = []
    Enum = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def cb(h, l):
        pid = wt.DWORD(); u.GetWindowThreadProcessId(h, ctypes.byref(pid))
        if pid.value in pids and u.IsWindowVisible(h):
            n = u.GetWindowTextLengthW(h); b = ctypes.create_unicode_buffer(n + 1); u.GetWindowTextW(h, b, n + 1)
            t = b.value.strip()
            if u.GetWindow(h, 4) or (t and not t.startswith("DaVinci Resolve")):
                out.append((h, t or "(no title)"))
        return True
    u.EnumWindows(Enum(cb), 0)
    return out


def run_active():
    try:
        sys.path.insert(0, WORK)
        import alert as al
        return al.run_active() or os.environ.get("VB_GUARD_TEST") == "1"
    except Exception:
        return False


def guard_dialogs(seen):
    """a 'Save current project' box is cancelled at once (the pipeline never wants it - it only comes from saving the
    blank 'Untitled Project'); any other box open > 2 min during a run -> one line + one alert naming it"""
    import ctypes
    try:
        ds = dialogs()
    except Exception:
        return
    now, live = time.time(), set()
    for h, t in ds:
        live.add(h)
        if any(w in t.lower() for w in SAVE_WORDS) and run_active():
            ctypes.windll.user32.PostMessageW(h, 0x0010, 0, 0)     # WM_CLOSE = Cancel - nothing is saved or lost
            write(f"OK - closed Resolve's '{t}' box (Cancel) so the run doesn't sit waiting")
            continue
        first = seen.setdefault(h, [now, False])
        if now - first[0] >= DIALOG_ALERT_S and not first[1]:
            first[1] = True
            write(f"DIALOG OPEN for {int(now - first[0])} s: '{t}' - Resolve may be waiting for a click")
            _alert("is waiting for a click", f"a Resolve box '{t}' has been open {int(now - first[0]) // 60} min")
    for h in list(seen):
        if h not in live:
            seen.pop(h)


HEARTBEAT = ("tournament-status.txt", "run-match-status.txt", "tournament-phases.json", "run-match-result.json",
             "bookends-log.txt", "fix-audio-log.txt", "tournament-log.txt", "tavo-log.txt", "copy-card-log.txt",
             "yt-upload-status.txt")
STALL_S = 10 * 60


def check_stall(said):
    """2026-11-23 (zz test: the timeline was left PLAYING, which blocks every Resolve scripting call, so the run sat
    16 min without a word): a run that is mid-way (last status line not final, not an upload) but whose files haven't
    changed for 10 min -> one line + one alert. Resolve itself still answers Windows, so GONE/FROZEN never fire."""
    try:
        mt = {f: os.path.getmtime(os.path.join(WORK, f)) for f in HEARTBEAT if os.path.exists(os.path.join(WORK, f))}
        if not mt:
            return
        newest = max(mt.values())
        idle = time.time() - newest
        if idle < STALL_S or idle > 3 * 3600:
            return
        st_f = max((f for f in ("tournament-status.txt", "run-match-status.txt") if f in mt), key=lambda f: mt[f], default=None)
        last = open(os.path.join(WORK, st_f), encoding="utf-8").read().strip().splitlines()[-1] if st_f else ""
        if any(k in last for k in ("STOPPED", "RUN DONE", "EXPORTS DONE", "DRY RUN DONE", "ZZ TEST", "upload", "UPLOAD")):
            return
        if said.get("stall") == newest:
            return
        said["stall"] = newest
        write(f"RUN STALLED - no progress for {int(idle // 60)} min (last: {last[9:120]}) - Resolve may be playing the "
              "timeline or showing a box")
        _alert("is holding up the run", f"The volleyball run hasn't moved for {int(idle // 60)} min. In Resolve: if the "
               "timeline is playing, press Stop (spacebar); if a box is open, tell Claude what it says")
    except Exception:
        pass


def main():
    if other_copy_running():
        return
    open(PID, "w").write(str(os.getpid()))
    t_start, hung_since, gone_since = time.time(), None, None
    said, seen = {}, {}
    while time.time() - t_start < 8 * 3600:
        try:
            s = status()
        except Exception as e:
            s = "UNKNOWN"
        now = time.time()
        if s == "HUNG":
            hung_since = hung_since or now
            gone_since = None
            secs = int(now - hung_since)
            write(f"FROZEN for {secs} s (since {time.strftime('%H:%M:%S', time.localtime(hung_since))})"
                  if secs >= FROZEN_AFTER else f"SLOW ({secs} s not responding)")
            if secs >= FROZEN_AFTER and not said.get("FROZEN"):
                said["FROZEN"] = True
                _alert("FROZEN", f"Resolve not responding for {secs} s")
        elif s == "GONE":
            hung_since = None
            if not gone_since:
                _alert("GONE", "Resolve closed or crashed at " + time.strftime("%H:%M"))
            gone_since = gone_since or now
            write("GONE (Resolve not running)")
            if now - gone_since > 15 * 60:
                break
        else:
            hung_since = gone_since = None
            for k_ in [k_ for k_ in said if k_ != "stall"]:
                said.pop(k_)
            write(s)
            guard_dialogs(seen)
            check_stall(said)
        time.sleep(20)
    try:
        os.remove(PID)
    except OSError:
        pass


if __name__ == "__main__":
    main()
