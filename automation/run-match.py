r"""
run-match.py — hands-off match chain (2026-10-07, the owner approved the idea).

Runs the whole "start the volleyball workflow" chain on the PC without Claude
checking in between steps: card copy -> setup -> finish (waits by itself) ->
export -> small approval images. Each step starts the moment the previous one
ends. Same scripts, same settings, same results as running the phases one by one.

    PY run-match.py [--recent] [--folder "<match folder>"] [--event "YRV 15U Tournament" | --ask-event]
                    [--offset N] [--tavo] [--hold-export] [--project "zz ..."] [--export-name "zz ..."]

  --ask-event    (2026-10-08) Claude asked the owner for the event while the card copies; his
                 answer arrives as event-pending.txt (written after this run started; "none"
                 = no event). Waited for up to 10 min before setup, then it goes on without.

Early picture check (2026-10-08, every match): ~1 min after the start it grabs one frame from
the card (or --folder) and writes _overlay_check\picture-check.jpg (4 options; status line
"PICTURE CHECK READY"). the owner's answer arrives as picture-pending.txt ("1".."4", optionally
"bottom"/"centre", or "z=1.08 s=1.04 p=0.90 a=top"); it's applied to the V1 camera clips just
before the export. No answer 10 min after finish -> option 1 (as filmed). --no-picture-check skips it.

2026-10-08 additions: after finish it picks the thumbnail itself (prep-upload thumbnail auto)
and puts review sheet + thumbnail + YouTube text into _overlay_check\approval\; after the
export starts it measures the real render speed (~6 min in) for the finish time; and it
writes run-summary.txt (flags, event, TAVO, files, finish time) for Claude to read.

  --offset N     (2026-10-14) the camera was already recording N s before START was tapped (positive =
                 camera early). Writes "offset": N into THIS match folder's copy of the scorekeeper .json
                 only (never the original on Google Drive) before setup. Without --offset, if copy-card
                 measured a camera-vs-START gap of more than 3 s, the run says so (status line "OFFSET
                 SUGGESTED" + offset-suggestion.txt, same ~1 min as the picture check) and Claude asks
                 the owner; his answer arrives as offset-pending.txt ("yes" / a number / "no"), waited for up
                 to 10 min only if Claude wrote offset-asked.txt. Nothing is applied without --offset or a "yes";
                 otherwise run-summary.txt gets a FLAG line with the suggested --offset.
  --folder       skip the card copy and use this match folder (re-runs, tests)
  --hold-export  stop after finish (picture check first); export later by phase
  --project / --export-name   test names (Northside folder only, "zz ...")

Talks to Resolve through Resolve Studio's own external scripting (Resolve must be
open and started by the owner, not by the Claude app — checked). Never starts Resolve.

Status: run-match-status.txt (one line per step). The last line is one of
  RUN READY FOR APPROVAL ...   (approval images ready; export end ESTIMATED — 2026-10-19: sent before the export starts)
  EXPORT RUNNING ...           (export started; measured finish time)
  RUN DONE — EXPORT OK ...     (2026-11-11: the run now waits for the export, checks it and - after the owner's OK in
                               upload-approved.txt - uploads it by itself; only with --auto-finish)
  RUN READY FOR PICTURE CHECK  (--hold-export)
  RUN STOPPED: <reason>        (nothing after the failed step was done)
Full phase results: run-match-result.json. Phase logs still go to prepare-log.txt.
"""
import re
import argparse, json, os, subprocess, sys, time, traceback
sys.path.insert(0, r"C:\Users\YOURNAME\scoreboard-pipeline")

W = r"C:\Users\YOURNAME\scoreboard-pipeline"
PY = r"C:\Python314\python.exe"
OC = W + r"\_overlay_check"
STATUS = W + r"\run-match-status.txt"
RESULT = W + r"\run-match-result.json"
SUMMARY = W + r"\run-summary.txt"
PENDING = W + r"\event-pending.txt"
PIC_PENDING = W + r"\picture-pending.txt"
PIC_OUT = W + r"\_overlay_check\picture-check.jpg"
PIC_OPTIONS = {1: ("as filmed", 1.00, 1.00, 1.00), 2: ("brighter", 1.00, 1.06, 0.85),
               3: ("brighter + zoom 5%", 1.05, 1.06, 0.85), 4: ("brighter + zoom 10%", 1.10, 1.06, 0.85)}
T_START = time.time()
NOWIN = 0x08000000
UTF8 = dict(os.environ, PYTHONIOENCODING="utf-8")
results = {}
sys.path.insert(0, W)
import offset_tools as ot                     # 2026-10-14: camera-start offset (see --offset)
OFF_SUGGEST = W + r"\offset-suggestion.txt"


def st(msg, first=False):
    if first:                                        # 2026-11-09 (review finding 18): an old file can't pass for today's
        msg += time.strftime("  [run date %Y-%m-%d]")
    with open(STATUS, "w" if first else "a", encoding="utf-8") as f:
        f.write(time.strftime("%H:%M:%S ") + msg + "\n")


def save():
    with open(RESULT, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=1, ensure_ascii=False, default=str)


def make_picture_check(clip):
    try:
        r = subprocess.run([PY, W + r"\make-picture-check.py", clip, PIC_OUT], cwd=W, env=UTF8,
                           capture_output=True, text=True, timeout=120, creationflags=NOWIN)
        line = [l for l in r.stdout.splitlines() if l.startswith("PICTURE CHECK:")]
        results["picture_check"] = line[0] if line else "FAILED " + (r.stdout + r.stderr)[-300:]
        if line:
            st("PICTURE CHECK READY: " + PIC_OUT)
    except Exception as e:
        results["picture_check"] = "FAILED " + repr(e)


def parse_choice(txt):
    """'3', '4 bottom', 'z=1.08 s=1.04 p=0.9 a=top' -> (label, zoom, slope, power, anchor)"""
    t = txt.strip().lower()
    anchor = "bottom" if "bottom" in t else ("centre" if ("centre" in t or "center" in t) else "top")
    kv = dict(x.split("=", 1) for x in t.replace(",", " ").split() if "=" in x)
    if kv:
        z, sl, pw = float(kv.get("z", 1)), float(kv.get("s", 1)), float(kv.get("p", 1))
        anchor = {"b": "bottom", "c": "centre"}.get(kv.get("a", "t")[:1], "top")
        return (f"custom zoom {z} slope {sl} power {pw}", z, sl, pw, anchor)
    for ch in t:
        if ch.isdigit() and int(ch) in PIC_OPTIONS:
            label, z, sl, pw = PIC_OPTIONS[int(ch)]
            return (f"option {ch}: {label}", z, sl, pw, anchor)
    return ("option 1: as filmed (answer not understood: " + txt[:40] + ")",) + PIC_OPTIONS[1][1:] + ("top",)


CLIP_FIX_FOLDER = None


def apply_clip_fix(r):
    """2026-11-02 (Nov 1 Bayside: camera restarted with the wrong profile): the match folder's
    clip-fix.txt {"clips": ["_0010_", ...], "zoom": z, "pan": px, "tilt": px, "slope": s, "power": p}
    re-frames / brightens ONLY those camera clips (make-tavo.py reads the same file). Returns a log line."""
    pf = os.path.join(CLIP_FIX_FOLDER or "", "clip-fix.txt")
    if not CLIP_FIX_FOLDER or not os.path.exists(pf):
        return ""
    cf = json.load(open(pf, encoding="utf-8"))
    p = r.GetProjectManager().GetCurrentProject()
    tl = None
    for i in range(1, p.GetTimelineCount() + 1):
        x = p.GetTimelineByIndex(i)
        if x.GetName().startswith("Match"):
            tl = x; break
    if not tl:
        return "clip fix: no Match timeline"
    p.SetCurrentTimeline(tl)
    z, sl, pw = float(cf.get("zoom", 1)), float(cf.get("slope", 1)), float(cf.get("power", 1))
    r.OpenPage("color")
    done = []
    for it in tl.GetItemListInTrack("video", 1) or []:
        if any(k in it.GetName() for k in cf.get("clips", [])):
            ok = (it.SetProperty("ZoomX", z) and it.SetProperty("ZoomY", z) and it.SetProperty("Pan", float(cf.get("pan", 0)))
                  and it.SetProperty("Tilt", float(cf.get("tilt", 0))))
            if sl != 1 or pw != 1:
                ok = ok and it.SetCDL({"NodeIndex": "1", "Slope": f"{sl} {sl} {sl}", "Offset": "0 0 0",
                                       "Power": f"{pw} {pw} {pw}", "Saturation": "1.0"})
            done.append(it.GetName() + ("" if ok else " (FAILED)"))
    r.OpenPage("edit")
    r.GetProjectManager().SaveProject()
    return f"clip fix (clip-fix.txt): zoom {z}, pan {cf.get('pan', 0)}, tilt {cf.get('tilt', 0)}, slope {sl}, power {pw} on " + ", ".join(done)


def save_picture_choice(folder, choice):
    """2026-12-06: every TAVO file uses the YouTube edit (zoom + brightness) - make-tavo.py reads this"""
    if not folder:
        return
    try:
        label, z, sl, pw, anchor = choice
        os.makedirs(os.path.join(folder, "_workflow"), exist_ok=True)
        json.dump({"label": label, "zoom": z, "slope": sl, "power": pw, "anchor": anchor,
                   "written": time.strftime("%Y-%m-%d %H:%M:%S")},
                  open(os.path.join(folder, "_workflow", "picture-choice.json"), "w", encoding="utf-8"), indent=1)
    except Exception:
        pass


def apply_picture(r, choice, folder=None, n=1, since=None, say=None):
    """zoom / framing / brightness on the V1 camera clips of the Match timeline (notes: per-match tweaks).
    2026-12-08 (the owner films at 1x): auto_zoom adds the approved framing when the choice has no zoom of its own."""
    folder = folder or CLIP_FIX_FOLDER
    try:
        import auto_zoom as _az
        choice, zl = _az.apply_to_choice(choice, folder, n, T_START if since is None else since, say or st)
        if zl:
            results["framing"] = zl
    except Exception as e:
        (say or st)(f"*** framing failed ({e!r:.120}) - no zoom")
    label, z, sl, pw, anchor = choice
    save_picture_choice(folder, choice)
    if z == 1 and sl == 1 and pw == 1:
        cf = apply_clip_fix(r)
        return label + " — nothing to change" + (f"; {cf}" if cf else "")
    p = r.GetProjectManager().GetCurrentProject()
    tl = None
    for i in range(1, p.GetTimelineCount() + 1):
        x = p.GetTimelineByIndex(i)
        if x.GetName().startswith("Match"):
            tl = x; break
    if not tl:
        raise RuntimeError("no Match timeline")
    p.SetCurrentTimeline(tl)
    import auto_zoom as _az
    pan, tilt = _az.offsets(z, anchor)                # 2026-12-08: same as before for top / bottom / centre, plus xy framing
    items = tl.GetItemListInTrack("video", 1) or []
    r.OpenPage("color")
    ok = 0
    for it in items:
        a1 = it.SetProperty("ZoomX", z) and it.SetProperty("ZoomY", z) and it.SetProperty("Tilt", tilt) and it.SetProperty("Pan", pan)
        a2 = True
        if sl != 1 or pw != 1:
            a2 = it.SetCDL({"NodeIndex": "1", "Slope": f"{sl} {sl} {sl}", "Offset": "0 0 0",
                            "Power": f"{pw} {pw} {pw}", "Saturation": "1.0"})
        ok += bool(a1 and a2)
    r.OpenPage("edit")
    r.GetProjectManager().SaveProject()
    chk = items[0].GetProperty("ZoomX") if items else None
    if ok != len(items) or not items:
        raise RuntimeError(f"applied to {ok} of {len(items)} clips")
    cf = apply_clip_fix(r)                     # 2026-11-02: per-clip fix wins over the whole-match choice
    where = f"{anchor} edge kept" if not str(anchor).startswith("xy:") else "framed"
    return f"{label}, {where} — applied to {ok} camera clips (ZoomX now {chk}, Pan {pan:.0f}, Tilt {tilt:.0f})" + (f"; {cf}" if cf else "")


def apply_bright(r, sl, pw):
    """2026-11-22: auto_bright's slope/power on every V1 camera clip of the Match timeline (clip-fix.txt clips are
    re-done right after by apply_clip_fix, so a per-clip fix still wins)"""
    p = r.GetProjectManager().GetCurrentProject()
    tl = next((x for x in (p.GetTimelineByIndex(i) for i in range(1, p.GetTimelineCount() + 1)) if x.GetName().startswith("Match")), None)
    if not tl:
        return "no Match timeline - not applied"
    p.SetCurrentTimeline(tl)
    items = tl.GetItemListInTrack("video", 1) or []
    r.OpenPage("color")
    ok = sum(bool(it.SetCDL({"NodeIndex": "1", "Slope": f"{sl} {sl} {sl}", "Offset": "0 0 0", "Power": f"{pw} {pw} {pw}",
                             "Saturation": "1.0"})) for it in items)
    r.OpenPage("edit")
    r.GetProjectManager().SaveProject()
    return f"applied to {ok} of {len(items)} camera clips"


UPDATE_TITLES = ("Software Update", "DaVinci Resolve Update", "Update Available")


def resolve_popups():
    """2026-11-02: a Resolve pop-up ("Message" window, e.g. Audio Output after a monitor/speaker change)
    blocks every scripting call - and it can open off-screen where a 2nd monitor used to be. Finds them,
    moves them onto the main screen, returns how many (the run stops so Claude can look at it)."""
    try:
        import ctypes, ctypes.wintypes as wt
        u = ctypes.windll.user32
        r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq Resolve.exe", "/FO", "CSV", "/NH"], capture_output=True, text=True,
                           creationflags=0x08000000)
        pids = {int(x.split('","')[1]) for x in r.stdout.strip().splitlines() if x.startswith('"Resolve.exe"')}
        found = []
        other = []
        Enum = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        def cb(h, l):
            pid = wt.DWORD(); u.GetWindowThreadProcessId(h, ctypes.byref(pid))
            if pid.value in pids and u.IsWindowVisible(h):
                n = u.GetWindowTextLengthW(h); b = ctypes.create_unicode_buffer(n + 1); u.GetWindowTextW(h, b, n + 1)
                if b.value == "Message":
                    found.append(h)
                elif b.value in UPDATE_TITLES:
                    upd.append(h)
                elif b.value.strip() and (u.GetWindow(h, 4) or not b.value.startswith("DaVinci Resolve")):
                    other.append((h, b.value.strip()))        # 2026-11-09 (review finding 16): any other dialog
            return True
        upd = []
        u.EnumWindows(Enum(cb), 0)
        for h in upd:                                # 2026-11-09: Resolve's update prompt is closed, never installed
            u.PostMessageW(h, 0x0010, 0, 0)          # WM_CLOSE (Nov 8: it blocked "create project" at 23:14)
        if upd:
            time.sleep(2)
            try:
                st("Resolve's Software Update window was closed (nothing installed)")
            except Exception:
                pass
        for h in found:
            u.SetWindowPos(h, 0, 200, 600, 0, 0, 0x0001 | 0x0004)
        # 2026-11-09 (review finding 16): a window we don't know (not the main window, not "Message", not an update
        # prompt) is moved onto the main screen and reported once by title - it may block scripting. The run does not
        # stop for it (some Resolve windows are harmless); if a later step fails, the stop reason names it.
        OPEN_WINDOWS[:] = sorted({t for _, t in other})
        for h, t in other:
            u.SetWindowPos(h, 0, 200, 600, 0, 0, 0x0001 | 0x0004)
            if t not in SAID_WINDOWS:
                SAID_WINDOWS.add(t)
                try:
                    st(f"Resolve has a window open: '{t}' (moved onto the main screen) - it can block Resolve; "
                       f"close it if the run stops")
                except Exception:
                    pass
        return len(found)
    except Exception:
        return 0


OPEN_WINDOWS, SAID_WINDOWS = [], set()


def drop_empty_last_sets(folder):
    import glob
    js = glob.glob(os.path.join(folder, "*.json"))
    if len(js) != 1:
        return None
    paths = [js[0]] + [o for o in glob.glob(os.path.join(folder, "*.original.txt"))]
    dropped = None
    for pth in paths:
        try:
            d = json.load(open(pth, encoding="utf-8"))
        except Exception:
            continue
        ev = d.get("events") or []
        sets = sorted({int(e.get("set", 0)) for e in ev})
        gone = []
        while len(sets) > 1:
            last = sets[-1]
            pts = [e for e in ev if int(e.get("set", 0)) == last]
            if any(e.get("score1") or e.get("score2") for e in pts):
                break
            gone.append(last)
            ev = [e for e in ev if int(e.get("set", 0)) != last]
            sets.pop()
        if not gone:
            continue
        d["events"] = ev
        d["timeouts"] = [t for t in (d.get("timeouts") or []) if int(t.get("set", 0)) not in gone]
        if ev and ev[-1].get("at"):
            d["endedAt"] = ev[-1]["at"]
        d["droppedEmptySets"] = sorted(set(d.get("droppedEmptySets", [])) | set(gone))
        json.dump(d, open(pth, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        dropped = sorted(gone)
    if dropped:
        w = ", ".join(str(n) for n in dropped)
        return f"format: set {w} had no points (started by mistake) - left out of the video; the Google Drive file is untouched"
    return None


def detect_age(folder):
    """2026-11-09 (review finding 19): "Lakeview Lightning 15u" -> "15U" (the opponent's name ends with an age group).
    None when it doesn't, or when the folder's .json can't be read."""
    import glob as _g, re as _re
    js = _g.glob(os.path.join(folder, "*.json"))
    if len(js) != 1:
        return None
    try:
        t2 = str(json.load(open(js[0], encoding="utf-8")).get("team2") or "").strip()
    except Exception:
        return None
    m_ = _re.search(r"\s(\d{1,2})\s?[uU]$", t2)
    return f"{m_.group(1)}U" if m_ else None


def apply_age(folder, age):
    """youtube-age.txt for YouTube + the intro; the age is dropped from the scoreboard name (folder copies only)"""
    open(os.path.join(folder, "youtube-age.txt"), "w", encoding="utf-8").write(age.strip())
    # 2026-11-02: the age goes on YouTube only - drop it from the scoreboard name if the
    # scorekeeper name ends with it ("Eastview Apex 15u" -> "Eastview Apex"); folder copies only
    import glob as _g, re as _re
    num_ = _re.sub(r"\D", "", age)
    for jp_ in _g.glob(os.path.join(folder, "*.json")) + _g.glob(os.path.join(folder, "*.original.txt")):
        try:
            d_ = json.load(open(jp_, encoding="utf-8"))
            t2_ = str(d_.get("team2") or "")
            new_ = _re.sub(r"\s" + num_ + r"\s?[uU]$", "", t2_.rstrip()) if num_ else t2_   # "15u", "15U", "15 U"
            if new_ != t2_ and new_.strip():
                d_["team2"] = new_.rstrip()
                json.dump(d_, open(jp_, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        except Exception:
            pass


BG_MARKS = (("audio", "fix-audio-log.txt", ("AUDIO READY",)), ("intro", "bookends-log.txt", ("INTRO READY", "INTRO SKIPPED")),
            ("summary", "bookends-log.txt", ("SUMMARY READY",)), ("wipes", r"set-wipe\set-wipe-log.txt", ("WIPE READY",)))


def bg_mark(seen, t0):
    """2026-11-09 (review finding 22): when each background job was first seen ready, s after setup"""
    for k, f, keys in BG_MARKS:
        if k not in seen and any(x in _rd(os.path.join(W, f)) for x in keys):
            seen[k] = round(time.time() - t0)


def summary(extra=()):
    keys = ("project:", "FLAG", "***", "event:", "set breaks", "time-out", "TAVO", "missing", "ERROR")
    lines = []
    for ph in ("setup", "finish", "export"):
        for res in results.get(ph, [])[-1:]:
            for l in res.get("log") or []:
                if any(k in l for k in keys) and l not in lines:
                    lines.append(l)
    try:                                      # 2026-11-02: the background sync check, if it has finished
        sc = open(os.path.join(CLIP_FIX_FOLDER or "", "sync-check.txt"), encoding="utf-8").read().strip().splitlines()
    except Exception:
        sc = []
    ctf = [l for l in results.get("camera_time", []) if l.startswith("FLAG") or "points placed" in l]   # 2026-11-03: camera-clock flags + gap
    ctf += [l for l in results.get("picture_joins", []) if l.startswith("FLAG")]                       # 2026-11-03: picture changed after a restart
    with open(SUMMARY, "w", encoding="utf-8") as f:
        f.write("\n".join([time.strftime("written %Y-%m-%d %H:%M")]   # 2026-11-09 (review finding 18)
                          + list(extra) + results.get("offset_lines", []) + ctf + sc + lines) + "\n")



def start_archive(say):
    """2026-11-22 (FIXES-TODO #11): the copy to J: after the last export - shared code in auto_upload.py"""
    import auto_upload as _au
    _au.start_archive(say, PY, W)


def apply_format(folder, a):
    """2026-11-22 (#8/#9): --two-sets / --winner N on the match folder's copy only (fix-format.py)"""
    args = [PY, W + r"\fix-format.py", folder] + (["--two-sets"] if a.two_sets else []) + (["--winner", a.winner] if a.winner else [])
    r_ = subprocess.run(args, capture_output=True, text=True, creationflags=0x08000000)
    out = ((r_.stdout or r_.stderr).strip().splitlines() or ["no output"])[-1]
    if "skipped" in out or r_.returncode:
        stop("format correction failed: " + out)
    return "format: " + out


def stop(reason):
    try:                                             # 2026-11-09: name any Resolve window that may be the cause
        resolve_popups()
        if OPEN_WINDOWS:
            reason += " (Resolve window open: " + ", ".join(f"'{t}'" for t in OPEN_WINDOWS) + ")"
    except Exception:
        pass
    try:                                             # 2026-11-22 (#6): name the cause + the exact rerun command
        import alert as _al
        cause = _al.resolve_cause(json.dumps(results, default=str)[-6000:])
        if cause and cause not in reason:
            reason = cause + " - " + reason
        if CLIP_FIX_FOLDER and "rerun:" not in reason:
            keep, skip = [], False
            for x in sys.argv[1:]:
                if skip:
                    skip = False; continue
                if x in ("--folder", "--team"):
                    skip = True; continue
                if x in ("--recent", "--latest", "--rebuild"):
                    continue
                keep.append(f'"{x}"' if " " in x else x)
            reason += f' - rerun: run-match.py --folder "{CLIP_FIX_FOLDER}" --rebuild ' + " ".join(keep)
    except Exception:
        _al = None
    save()
    try:
        summary(["RUN STOPPED: " + reason])
    except Exception:
        pass
    st("RUN STOPPED: " + reason)
    try:                                             # 2026-11-22 (#1): sound + PC pop-up + phone push
        _al.alert("Volleyball run STOPPED", reason[:300])
    except Exception:
        pass
    sys.exit(1)


CUR = {"r": None}
RECOVER = {"n": 0}
RECOVER_MAX = 2          # crash recoveries per run
RECOVER_WAIT = 30 * 60   # how long to wait for the owner to reopen Resolve


class RProxy:
    """2026-11-22 (#2): every holder of 'r' talks to the CURRENT Resolve connection, so after a crash + reopen the
    run carries on with the new one (the old object returns None for everything)."""
    def __getattr__(self, k):
        return getattr(CUR["r"], k)


def _scriptapp():
    try:
        import DaVinciResolveScript as d
        r = d.scriptapp("Resolve")
        return r if r and r.GetProjectManager() else None
    except Exception:
        return None


def resolve_died(tb=""):
    try:
        import preflight as _pf
        running, _m, _p = _pf.resolve_info()
    except Exception:
        running = True
    return (not running) or "'NoneType' object" in tb or "NoneType" in tb


def recover(name, a):
    """2026-11-22 (FIXES-TODO #2, Nov 21 match 1): Resolve crashed mid-run -> alert the owner, wait for him to reopen it,
    reconnect, reopen the match project, check its timelines + camera clips, save, and carry on. None = can't."""
    if RECOVER["n"] >= RECOVER_MAX:
        return None
    RECOVER["n"] += 1
    t_crash = time.strftime("%H:%M")
    st(f"RESOLVE CRASHED during {name} at {t_crash} — restarting it automatically (up to {RECOVER_WAIT // 60} min); "
       "the run carries on by itself")
    try:
        import alert as _al
        os.environ["VB_ALERT_FORCE"] = "1"
        _al.alert("Resolve crashed - restarting it", f"Resolve crashed at {t_crash} during {name}. The run is restarting "
                  "DaVinci Resolve itself and carries on - nothing to do unless another message says so.",
                  key="recover " + t_crash)
        os.environ.pop("VB_ALERT_FORCE", None)
    except Exception:
        pass
    t0, r2 = time.time(), None
    try:
        import preflight as _pf
    except Exception:
        _pf = None
    while time.time() - t0 < RECOVER_WAIT:
        time.sleep(15)
        try:
            running, mins, parent = _pf.resolve_info() if _pf else (True, None, "")
        except Exception:
            running, parent = True, ""
        if not running:
            if _pf and not RECOVER.get("started"):        # 2026-11-22 (#28): start it ourselves (never force-close)
                RECOVER["started"] = _pf.start_resolve(st)
            continue
        if "claude" in (parent or ""):
            st("Resolve was reopened by the Claude app - the owner: close it and reopen it from the Start menu")
            continue
        r2 = _scriptapp()
        if r2:
            time.sleep(20)                        # let it finish starting up
            r2 = _scriptapp() or r2
            break
    if not r2:
        st(f"recovery: Resolve not back after {RECOVER_WAIT // 60} min")
        return None
    RECOVER.pop("started", None)
    CUR["r"] = r2
    if name == "setup":                           # half-built project: rebuild as the next free vN
        a.rebuild = True
        st("recovery: Resolve is back - setup runs again as a new project version")
        return r2
    try:
        proj = json.load(open(W + r"\prepare-state.json", encoding="utf-8"))["project"]
    except Exception:
        st("recovery: no prepare-state.json - can't tell which project to reopen"); return None
    pm = r2.GetProjectManager()
    p = None
    for _ in range(3):
        cur = pm.GetCurrentProject()
        p = cur if cur and cur.GetName() == proj else pm.LoadProject(proj)
        if p:
            break
        time.sleep(10)
    if not p:
        st(f"recovery: couldn't reopen project '{proj}'"); return None
    tl = next((x for x in (p.GetTimelineByIndex(i) for i in range(1, p.GetTimelineCount() + 1))
               if x.GetName().startswith("Match ")), None)
    if not tl:
        st(f"recovery: project '{proj}' has no Match timeline"); return None
    try:
        src = open(W + r"\prepare-match.py", encoding="utf-8").read()
        g = {"resolve": r2, "__name__": "pmrecover", "json": json, "os": os}
        exec(src[src.index("def v1_problems"):src.index("\ndef export():")], g)
        bad = g["v1_problems"](tl, CLIP_FIX_FOLDER or os.path.dirname(json.load(open(W + r"\prepare-state.json", encoding="utf-8"))["json"]))
    except Exception as e:
        bad = []
        results["recover_check_error"] = repr(e)[:300]
    if bad:
        st("recovery: camera clips changed after the crash - " + "; ".join(bad[:2])); return None
    r2.OpenPage("edit")
    pm.SaveProject()
    st(f"recovered: reopened '{proj}', timelines + camera clips checked, saved — carrying on with {name}")
    return r2


def connect():
    sys.path.append(r"C:\ProgramData\Blackmagic Design\DaVinci Resolve\Support\Developer\Scripting\Modules")
    os.environ.setdefault("RESOLVE_SCRIPT_LIB", r"C:\Program Files\Blackmagic Design\DaVinci Resolve\fusionscript.dll")
    try:
        import DaVinciResolveScript as d
        r = d.scriptapp("Resolve")
    except Exception as e:
        r = None
        results["connect_error"] = repr(e)
    if not r:
        try:                                          # 2026-11-22 (#28): closed -> start it through Explorer, once
            import preflight as _pf
            if not _pf.resolve_info()[0] and _pf.start_resolve(st):
                import DaVinciResolveScript as d
                r = d.scriptapp("Resolve")
        except Exception as e:
            results["start_resolve_error"] = repr(e)[:200]
    if not r:
        stop("can't reach Resolve — is it open? (Preferences > System > General > External scripting = Local)")
    ps = subprocess.run(["powershell", "-NoProfile", "-Command",
                         "$p=Get-CimInstance Win32_Process -Filter \"Name='Resolve.exe'\" | Select -First 1;"
                         "(Get-CimInstance Win32_Process -Filter \"ProcessId=$($p.ParentProcessId)\").Name"],
                        capture_output=True, text=True, timeout=30, creationflags=NOWIN)
    parent = ps.stdout.strip().lower()
    results["resolve_parent"] = parent
    if "claude" in parent:
        stop("Resolve was started by the Claude app — the owner: save, close and reopen Resolve from the Start menu")
    CUR["r"] = r
    return RProxy()


SRC = None
def phase(r, name, a, folder):
    global SRC
    if SRC is None:
        SRC = open(W + r"\prepare-match.py", encoding="utf-8").read()
    resolve_popups()                                 # 2026-11-09: an update prompt can appear mid-run
    g = {"resolve": r, "PM_PHASE": name, "PM_FOLDER": folder, "__name__": "pm"}
    if a.event: g["PM_EVENT"] = a.event
    if a.tavo: g["PM_TAVO"] = True
    if a.project: g["PM_PROJECT"] = a.project
    if a.export_name: g["PM_EXPORT_NAME"] = a.export_name
    if getattr(a, "live_scoreboard", False): g["PM_LIVE_SCOREBOARD"] = True
    try:
        exec(SRC, g)
    except SystemExit:
        pass
    except Exception:
        tb = traceback.format_exc()
        results[name + "_error"] = tb[-1500:]
        # 2026-11-22 (#2): Resolve crashed -> wait for it, reopen the project, check it, run the phase again.
        # Not for export / export_status (a crashed render can't be resumed) - those still stop with the cause + rerun command.
        if name in ("setup", "finish", "sb_prepare") and resolve_died(tb):
            save()
            if recover(name, a):
                return phase(RProxy(), name, a, folder)
        stop(f"{name} crashed — see run-match-result.json")
    res = g.get("result") or {}
    results.setdefault(name, []).append(res)
    save()
    return res


def _rd(path):
    try:
        return open(path, encoding="utf-8", errors="replace").read()
    except Exception:
        return ""


def background_ready():
    """2026-10-27 (review row 3): the finish phase's own readiness checks (prepare-match.py finish()
    step 1), from files only: audio ready, intro drawn (or skipped), summary drawn, set-break wipes made.
    A FAILED/ERROR line also counts as 'ready' so finish() runs at once and reports it."""
    fa, bl = _rd(W + r"\fix-audio-log.txt"), _rd(W + r"\bookends-log.txt")
    if "FAILED" in bl or "ERROR" in fa or "MISMATCH" in fa:
        return True
    if not ("AUDIO READY" in fa and ("INTRO READY" in bl or "INTRO SKIPPED" in bl) and "SUMMARY READY" in bl):
        return False
    try:                                              # same rule as prepare-match wipes_ready()
        cuts = json.load(open(W + r"\bookends.json", encoding="utf-8")).get("cuts", [])
        need = {"timeout" if c.get("kind") == "timeout" else (c.get("wipe") or "camera") if c.get("kind") == "camera"
                else c["next_set"] for c in cuts}
        if not need:
            return True
        sw = json.load(open(W + r"\set-wipe\set-wipe.json", encoding="utf-8"))
        have = set(sw.get("sets", [])) | set(sw.get("labels", []))
        return need <= have and "WIPE READY" in _rd(W + r"\set-wipe\set-wipe-log.txt")
    except Exception:
        return False


def export_waiting(r, a, folder, say_fn):
    """2026-10-19: the export phase answers "waiting" while the TAVO file encodes (retry in 60 s)
    and while the scoreboard pictures are drawn (retry in a few s); progress -> status every ~2 min."""
    res = phase(r, "export", a, folder)
    t0 = t_said = time.time()
    while res.get("waiting") and time.time() - t0 < 100 * 60:
        if len(results.get("export", [])) > 4:
            results["export"] = results["export"][-4:]
        if time.time() - t_said > 120:
            say_fn(last(res)); t_said = time.time()
        time.sleep(res.get("retry_s", 60))
        res = phase(r, "export", a, folder)
    return res


def last(res):
    lg = res.get("log") or []
    return lg[-1] if lg else str(res)[:200]


def shrink(src, dst, width=None, scale=None):
    from PIL import Image
    im = Image.open(src).convert("RGB")
    w = width or int(im.width * scale)
    im.resize((w, round(im.height * w / im.width)), Image.LANCZOS).save(dst, quality=85)
    return dst


def announce_offset(dest):
    """2026-10-14: as soon as copy-card has measured the camera-vs-START gap (or from the folder's
    copy-info.txt), say so — status line + offset-suggestion.txt — so Claude can ask the owner in the first
    message. Nothing is applied here."""
    try:
        sg = ot.suggest(dest)
    except Exception as e:
        results["offset_error"] = repr(e)
        return None
    if sg:
        sg["folder"] = dest
        with open(OFF_SUGGEST, "w", encoding="utf-8") as f:
            json.dump(sg, f)
        results["offset_suggestion"] = sg
        st(f"CAMERA START: {sg['text']} (gap {sg['gap']:+.0f} s) - handled automatically from the camera clock, no answer needed")
        save()
    return sg


def resolve_offset(a, folder):
    """Put the camera-start offset into THIS folder's .json copy (never the Drive original) - only with --offset N.
    2026-11-22 (audit A2): the offset question (offset-asked.txt / offset-pending.txt, last used 2026-10-25) was
    removed - since 2026-11-02 camera-time places the scores by the camera clock, and --offset stays for re-applies."""
    if a.offset is None:
        if results.get("offset_suggestion") or ot.suggest(folder):
            results["offset_lines"] = ["offset: automatic - clips placed by the camera clock (camera-time)"]
            st("offset: automatic from the camera clock (camera-time)")
            save()
        return
    val, how = a.offset, f"--offset {ot.fmt(a.offset)}"
    try:
        j, old = ot.write_offset(folder, val)
    except Exception as e:
        results["offset_lines"] = [f"FLAG: offset {ot.fmt(val)} s could NOT be written — {e!r}"]
        stop("offset couldn't be written into the match folder's .json — " + repr(e)[:150])
    results["offset"] = {"value": val, "how": how, "file": j, "old": old}
    results["offset_lines"] = [f"offset: {ot.fmt(val)} s applied to the scores in this match folder's {os.path.basename(j)} "
                               f"({how}; was {ot.fmt(old) if old is not None else 'none'}); the Google Drive original is untouched"]
    st("offset: " + results["offset_lines"][0][8:])
    save()


def zoom_preview(a, folder):
    """2026-12-08: auto_zoom framing preview (one jpg; Claude sends it, the owner answers in zoom-answer-1.txt). Own runs
    only - run-tournament makes its own per match. In the background so the run never waits for it."""
    if a.hold_export or a.export_only:
        return
    try:
        import auto_zoom as _az, threading
        if not _az.enabled(folder) or os.path.exists(os.path.join(folder, "_workflow", "zoom-choice.json")):
            return
        def _go():
            try:
                _az.preview(folder, 1, st)
            except Exception as e:
                st(f"*** framing preview failed ({e!r:.120}) - the safe framing will be used")
        threading.Thread(target=_go, daemon=True).start()
    except Exception as e:
        st(f"*** framing preview not started ({e!r:.120})")


def apply_picture_now(r, txt):
    """2026-10-26: --picture: apply a picture choice straight away (same parser as picture-pending.txt)"""
    try:
        results["picture"] = apply_picture(r, parse_choice(txt))
    except Exception as e:
        results["picture"] = "FAILED " + repr(e)
        stop("picture tweak didn't apply — " + repr(e)[:150])
    try:
        r.GetProjectManager().SaveProject()
    except Exception:
        pass
    st("picture: " + results["picture"])
    save()


def next_free_project(r, name):
    """2026-10-26 --rebuild: '<name>' taken -> '<name> v2', ' v3', ..."""
    pm = r.GetProjectManager()
    have = set(pm.GetProjectListInCurrentFolder() or [])
    base = re.sub(r" v\d+$", "", name)
    n = 2
    while f"{base} v{n}" in have:
        n += 1
    return f"{base} v{n}", n


# ---------------------------------------------------------------- auto-finish (2026-11-11, the owner "do #2")
# A single match now finishes like a tournament match: the run stays alive after EXPORT RUNNING, waits for
# the export, runs the export check (which also takes the scoreboard pictures off again) and - once Claude
# has written upload-approved.txt after the owner's OK - uploads it (Unlisted, Home Team channel + season
# playlist). Same gates as run-tournament.py: no upload without the OK, none while sync-check.txt is
# missing / skipped / has a FLAG (unless the OK says "sync-ok"), channel checked before any bytes are sent.
# Last status line: "RUN DONE — EXPORT OK ...". Only with --auto-finish; without it the run ends at EXPORT RUNNING as before.
UP_APPROVED = W + r"\upload-approved.txt"
UP_STATUS = W + r"\yt-upload-status.txt"
OWNER = W + r"\run-match-owner.txt"
PLAYLIST = "Home Team 14U \u2013 2026-2027 Season"
PLAYLIST_ID = "YOUR_PLAYLIST_ID"
AUTO_TEAM = "Home Team"
ME = f"{os.getpid()} {T_START:.0f}"


def claim_run():
    try:
        with open(OWNER, "w", encoding="utf-8") as f:
            f.write(ME)
    except Exception:
        pass


def still_mine():
    """False once a newer run-match (re-run, test) or a tournament has started: this run then goes quiet
    instead of writing into the newer run's status file."""
    try:
        if open(OWNER, encoding="utf-8").read().strip() != ME:
            return False
        ts = W + r"\tournament-status.txt"
        return not (os.path.exists(ts) and os.path.getmtime(ts) > T_START + 5)
    except Exception:
        return True


def upload_ok_text():
    """upload-approved.txt written after this run started: 'ok' / 'yes' / 'all' / '1' (+ 'sync-ok') -> its text
    (rules shared with run-tournament in auto_upload.approved, 2026-11-22 audit B1)"""
    try:
        if os.path.exists(UP_APPROVED) and os.path.getmtime(UP_APPROVED) >= T_START - 5:
            txt = open(UP_APPROVED, encoding="utf-8").read().strip().lower()
            import auto_upload as _au
            if _au.approved(txt, {1}, lone_sync_ok_means_all=True):
                return txt
    except Exception:
        pass
    return None


def sync_gate(folder, force, since):
    """the score-timing check before an automatic upload - shared code in auto_upload.py (2026-11-22 audit B1)"""
    import auto_upload as _au
    return _au.sync_gate(folder, force, since)


def upload_files(export_file):
    """YouTube text + thumbnail for this export: from this run's results, else beside the export"""
    base = re.sub(r" - YouTube( v\d+)?\.mp4$", "", export_file)
    text = results.get("youtube_text") or base + " - YouTube text.txt"
    thumb = results.get("thumbnail") or ""
    if not os.path.exists(str(thumb)):
        thumb = base + " - thumbnail.jpg"
    return text, thumb


def auto_finish(r, a, folder, res):
    f = res.get("file")
    test = ((a.project or "").lower().startswith("zz") or (a.export_name or "").lower().startswith("zz")
            or os.environ.get("HOME_TEST") == "1")
    try:
        project = r.GetProjectManager().GetCurrentProject().GetName()
    except Exception:
        project = None
    # 1. wait for the export (the measured finish time is re-said when it moves by more than 10 min)
    said, t0, s = results.get("eta_iso"), time.time(), {}
    while time.time() - t0 < 8 * 3600:
        time.sleep(30 if s.get("joining") else 60)
        if not still_mine():
            return
        try:
            cur = r.GetProjectManager().GetCurrentProject()
            if project and cur and cur.GetName() != project:
                st(f"auto-finish ended: project '{cur.GetName()}' is open instead of '{project}' — "
                   "check the export and upload by hand (run sheet: Upload)")
                return
        except Exception:
            pass
        s = phase(r, "export_status", a, folder)
        if len(results.get("export_status", [])) > 4:
            results["export_status"] = results["export_status"][-4:]
        if s.get("done") or not s.get("rendering"):
            break
        try:
            if s.get("eta_iso") and said and not s.get("joining") and abs(
                    time.mktime(time.strptime(said[:19], "%Y-%m-%dT%H:%M:%S")) -
                    time.mktime(time.strptime(s["eta_iso"][:19], "%Y-%m-%dT%H:%M:%S"))) > 600:
                said = s["eta_iso"]
                st(f"finish time now ~{s.get('eta')} ({said}, {s.get('percent')}%)")
        except Exception:
            pass
    if not still_mine():
        return
    if not s.get("ok"):
        stop("export stopped or its check failed — " + last(s)[:200])
    f = s.get("file") or f
    results["export_ok"] = f
    save()
    st(f"EXPORT OK: {f}")
    if not test:
        start_archive(st)                            # 2026-11-22 (#11)
    # 2. upload after the owner's OK
    if test:
        st("RUN DONE — EXPORT OK; upload skipped (test run)")
        return
    if (a.team or AUTO_TEAM) != AUTO_TEAM:
        st(f"RUN DONE — EXPORT OK; not uploaded by the run (team '{a.team}' — Claude asks the owner where it goes)")
        return
    text, thumb = upload_files(f)
    if not (os.path.exists(text) and os.path.exists(thumb)):
        st("RUN DONE — EXPORT OK; not uploaded by the run (YouTube text or thumbnail not found beside the export)")
        return
    t_up, waiting_said, held_said = time.time(), False, None
    auto_said = None
    while True:
        if not still_mine():
            return
        ok = upload_ok_text()
        if not ok:                                   # 2026-11-22: auto-upload when nothing is flagged
            try:
                import auto_upload as _au
                if _au.enabled() and not _au.held(T_START):
                    summ_ = [l for l in _rd(SUMMARY).splitlines() if l.startswith("FLAG") or "***" in l]
                    c_, why_ = _au.clean(folder, summ_)
                    if c_ == "ok":
                        ok = "auto"
                        st("auto-upload: nothing flagged and the score-timing check is OK - uploading without waiting for an OK")
                    elif c_ == "no" and auto_said != why_:
                        auto_said = why_
                        st(f"auto-upload not used ({why_}) - waits for the owner's OK")
                elif _au.enabled() and _au.held(T_START) and auto_said != "hold":
                    auto_said = "hold"
                    st("auto-upload not used (the owner said hold) - waits for his OK")
            except Exception as e:
                results["auto_upload_error"] = repr(e)[:200]
        try:                                         # 2026-12-05 (Codex review): "hold" beats an explicit OK too
            import auto_upload as _au
            if ok and ok != "auto" and _au.held(T_START):
                if time.time() - t_up > 3 * 3600:
                    st("RUN DONE — EXPORT OK; upload NOT done (the owner's hold still on after 3 h)")
                    return
                if held_said != "hold":
                    held_said = "hold"
                    st("upload on hold (the owner said hold) - goes when upload-hold.txt is changed to 'released'")
                time.sleep(30)
                continue
        except Exception as e:                       # can't tell whether the owner said hold -> wait and look again
            results["hold_check_error"] = repr(e)[:200]
            if time.time() - t_up > 3 * 3600:
                st("RUN DONE — EXPORT OK; upload NOT done (hold check kept failing)")
                return
            time.sleep(30)
            continue
        g = sync_gate(folder, bool(ok and "sync-ok" in ok), t_up) if ok else None
        if g == "ok":
            break
        if time.time() - t_up > 3 * 3600:
            st("RUN DONE — EXPORT OK; upload NOT done (" + ("no OK in 3 h" if not ok else g) + ")")
            return
        if not ok and not waiting_said:
            waiting_said = True
            st("export done — upload waits for the owner's OK (upload-approved.txt)")
        if ok and g.startswith("held") and held_said != g:
            held_said = g
            st(f"UPLOAD HELD - {g[6:]} - needs the owner's OK (upload-approved.txt 'ok sync-ok')")
        time.sleep(30)
    text, thumb = upload_files(f)                       # a thumbnail re-picked meanwhile keeps the same name
    st("uploading …")
    args = [PY, W + r"\yt-upload.py", "upload", "--channel", "main", "--expect-channel", AUTO_TEAM,
            "--video", f, "--text", text, "--thumb", thumb, "--playlist", PLAYLIST, "--playlist-id", PLAYLIST_ID]
    try:
        subprocess.run(args, cwd=W, env=dict(os.environ, PYTHONIOENCODING="utf-8"), creationflags=NOWIN,
                       timeout=4 * 3600)
    except Exception as e:
        results["upload_error"] = repr(e)
    whole = _rd(UP_STATUS)
    tail = whole.strip().splitlines()
    okl = [l for l in tail if "UPLOAD OK" in l]
    if okl and os.path.basename(f) in whole:
        line = okl[-1].split("UPLOAD OK ", 1)[1]
        results["upload"] = line.split()[0]
        for l in tail:
            if "NOT set" in l or "NOT found" in l:
                st("upload note: " + l[9:])
        save()
        st("RUN DONE — EXPORT OK, UPLOAD OK " + line[:200])
    else:
        results["upload"] = "FAILED"
        save()
        st("RUN DONE — EXPORT OK, but UPLOAD FAILED: " + (tail[-1][9:240] if tail else "no status"))


def export_tail(r, a, folder):
    # 6. export
    res = export_waiting(r, a, folder, st)
    st("export: " + last(res))
    if not res.get("ok"):
        stop("export didn't start — see run-match-result.json")
    eta, eta_iso, how = res.get("eta"), res.get("eta_iso"), "estimate"
    st(f"export started, done ~{eta} (estimate) — measuring the real speed …")
    # 7. measure the real render speed (2026-10-08): ~6 min in (less for short tests)
    try:
        mins = res.get("frames", 0) / 59.94 / 60
        # 2026-10-19: with the scoreboard pictures the speed is steady, so 2 min is enough
        # (approval goes out ~4 min sooner); live scoreboard: as before
        cap = 120 if res.get("scoreboard") == "pictures" else 360
        time.sleep(max(60, min(cap, mins * 60 * 0.15)))
        ms = phase(r, "export_status", a, folder)
        if ms.get("eta_iso"):
            eta, eta_iso, how = ms["eta"], ms["eta_iso"], f"measured at {ms.get('percent')}%"
        elif ms.get("done"):
            eta, eta_iso, how = time.strftime("%H:%M"), None, "already finished: " + last(ms)
    except Exception as e:
        results["measure_error"] = repr(e)
    results["eta_iso"] = eta_iso
    save()
    summary([f"folder: {folder}",
             f"export: {res.get('file')}  done ~{eta} ({how}; eta_iso {eta_iso})",
             "thumbnail: " + str(results.get("thumbnail")),
             "approval kit: " + " | ".join(results.get("approval_kit", [])),
             "event: " + (a.event or "none") + "   TAVO: " + ("on" if a.tavo else "off"),
             "picture: " + str(results.get("picture", "check skipped"))])
    st(f"EXPORT RUNNING — done ~{eta} ({eta_iso}, {how}); file {res.get('file')}")
    if a.auto_finish:
        auto_finish(r, a, folder, res)



def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--recent", action="store_true")
    ap.add_argument("--team", default="Home Team")      # 2026-11-09: copy-card picks only this team's newest file
    ap.add_argument("--folder"); ap.add_argument("--event"); ap.add_argument("--tavo", action="store_true")
    ap.add_argument("--hold-export", action="store_true")
    ap.add_argument("--ask-event", action="store_true")
    ap.add_argument("--no-event-lookup", action="store_true")   # 2026-11-24: don't take the event from the web app
    ap.add_argument("--no-picture-check", action="store_true")
    ap.add_argument("--project"); ap.add_argument("--export-name")
    ap.add_argument("--live-scoreboard", action="store_true")   # 2026-10-19: skip the scoreboard pictures
    ap.add_argument("--offset", type=float)      # seconds the camera started before START (positive = early)
    # 2026-10-26 (after the MYVB tournament):
    ap.add_argument("--rebuild", action="store_true")      # project exists -> use the next free "<name> vN" (+ "... - YouTube vN")
    ap.add_argument("--picture")                           # picture choice up front ("2", "1", "3 bottom", "z= s= p= a=") - no question
    ap.add_argument("--export-only", action="store_true")  # with --folder + --project: no setup/finish, just (picture +) export
    ap.add_argument("--age")                               # 2026-11-02: "15U" -> YouTube title/description only (youtube-age.txt)
    ap.add_argument("--youtube-name")                      # 2026-11-02: full opponent name for YouTube only (youtube-name.txt)
    ap.add_argument("--auto-finish", action="store_true")   # 2026-11-11: wait for the export, check it, upload after the owner's OK
    ap.add_argument("--two-sets", action="store_true")     # 2026-11-02: scorekeeper was set to best of 3 by mistake -> 2 sets total
    ap.add_argument("--crash-test", action="store_true")    # 2026-11-22: zz tests only - wait for the owner to close Resolve before finish
    ap.add_argument("--other-scorer", action="store_true")  # 2026-11-22 (#13): someone else scored on their own phone
    ap.add_argument("--winner", choices=["1", "2"])          # 2026-11-22 (#8): count team N the winners, last set (time ran out) not counted
    ap.add_argument("--no-zoom", action="store_true")      # 2026-12-08: filmed at 2x (or framing not wanted) - no auto framing
    a = ap.parse_args()
    if a.no_zoom:
        os.environ["AUTO_ZOOM"] = "off"
    # tests ("zz" project) never write the YouTube text / thumbnail into the match folder
    # (2026-10-08: a test overwrote the Northside folder's own thumbnail.jpg)
    # 2026-10-14 test guard: a zz (test) project runs only on a zz folder, and a test run
    # (HOME_TEST=1, set by zz-test.py) only as a zz project — never on a real match folder
    test = (a.project or "").lower().startswith("zz") or os.environ.get("HOME_TEST") == "1"
    if test and not (a.folder and os.path.basename(a.folder.rstrip("\\")).lower().startswith("zz")
                     and (a.project or "").lower().startswith("zz")):
        stop("test runs need a zz project AND a zz folder (--project \"zz …\" --folder \"…\\zz …\")")
    if test:
        os.environ.setdefault("PREP_OUT", OC + r"\zz-test-out")
        os.makedirs(os.environ["PREP_OUT"], exist_ok=True)
    FORMAT_MSG = None
    global CLIP_FIX_FOLDER
    CLIP_FIX_FOLDER = a.folder
    AGE_MSG = None
    if a.folder and os.path.isdir(a.folder):
        if not a.age and not a.export_only:
            a.age = detect_age(a.folder)
            if a.age:
                AGE_MSG = f"age: {a.age} taken from the opponent's name (YouTube title + intro; not on the scoreboard)"
        if a.age:
            apply_age(a.folder, a.age)
        if a.youtube_name:
            open(os.path.join(a.folder, "youtube-name.txt"), "w", encoding="utf-8").write(a.youtube_name.strip())
        if a.two_sets or a.winner:
            FORMAT_MSG = apply_format(a.folder, a)
    if a.export_only and not (a.folder and a.project):
        stop("--export-only needs --folder and --project")
    if a.picture:                                    # 2026-10-26: TAVO (made during setup) gets the same brightening, never the zoom
        try:
            if float(parse_choice(a.picture)[2]) > 1.0:
                os.environ["TAVO_BRIGHT"] = "1"
        except Exception:
            pass
    st("RUN STARTED " + " ".join(sys.argv[1:]), first=True)
    claim_run()                                      # 2026-11-11: an older run still waiting on its export goes quiet
    if resolve_popups():
        stop("a Resolve pop-up is waiting (moved onto the main screen) - it blocks every Resolve command; "
             "read it, close it, then run again")
    if FORMAT_MSG:
        st(FORMAT_MSG)
    if AGE_MSG:
        st(AGE_MSG)
    results["args"] = vars(a)
    if not a.export_only and os.environ.get("VB_ALERT_PARENT") != "1":   # 2026-11-22 (#16): everything missing, in one go
        try:
            import preflight as _pf
            _mi, _wa, _ln = _pf.check(tournament=False, need_card=not a.folder, ingest=True, say=st)
            if any("not open" in x for x in _mi):        # 2026-11-22 (#28): Claude may start Resolve itself
                _pf.start_resolve(st)
                _mi, _wa, _ln = _pf.check(tournament=False, need_card=not a.folder)
            st(_ln)
            if _mi:
                stop("pre-flight: " + "; ".join(_mi))
        except SystemExit:
            raise
        except Exception as e:
            st(f"pre-flight check failed to run ({e!r:.120}) - carrying on")
    try:
        os.remove(OFF_SUGGEST)                   # never leave an older run's suggestion behind
    except OSError:
        pass

    # 1. card copy (Resolve isn't needed yet, so the owner can still open it meanwhile)
    folder = a.folder
    if not folder:
        st("copying the card …")
        cp = subprocess.Popen([PY, W + r"\copy-card.py", "--recent" if a.recent else "--latest", "--team", a.team],
                              cwd=W, env=UTF8, creationflags=NOWIN)
        src_list = W + r"\copy-sources.txt"
        pic_done = a.no_picture_check or bool(a.picture)
        off_done = False
        while cp.poll() is None:                     # early picture check from the card (2026-10-08)
            if not off_done and a.offset is None and os.path.exists(src_list) and os.path.getmtime(src_list) >= T_START - 5:
                try:                                  # 2026-10-14: gap is known as soon as the copy starts
                    announce_offset(json.load(open(src_list, encoding="utf-8"))["dest"])
                except Exception as e:
                    results["offset_error"] = repr(e)
                off_done = True
            if not pic_done and os.path.exists(src_list) and os.path.getmtime(src_list) >= T_START - 5:
                try:
                    fl = json.load(open(src_list, encoding="utf-8"))["files"]
                    make_picture_check(fl[0] if len(fl) == 1 else max(fl[:2], key=os.path.getsize))
                except Exception as e:
                    results["picture_check"] = "FAILED " + repr(e)
                pic_done = True
            time.sleep(5)
        tail = open(W + r"\copy-card-log.txt", encoding="utf-8").read().strip().splitlines()[-1]
        results["copy"] = tail
        if "COPY OK" not in tail:
            stop("card copy: " + tail[9:])
        folder = tail.split(" — ")[-1].strip()
        st("copy ok: " + folder)
        zoom_preview(a, folder)                      # 2026-12-08: framing preview for the owner (auto_zoom)
        CLIP_FIX_FOLDER = folder                     # 2026-11-22: was only set for --folder runs (clip-fix + sync line in the summary)
        if a.two_sets or a.winner:                   # 2026-11-22 (#9): was silently skipped when the run copied the card itself
            st(apply_format(folder, a))
        if not a.age:                                # 2026-11-09 (review finding 19): age from the opponent's name
            a.age = detect_age(folder)
            if a.age:
                apply_age(folder, a.age)
                st(f"age: {a.age} taken from the opponent's name (YouTube title + intro; not on the scoreboard)")
    elif not a.no_picture_check and not a.export_only and not a.picture:   # 2026-10-26: no check when the choice is given
        import glob
        clips = sorted(glob.glob(os.path.join(folder, "DJI_*.MP4")))
        if clips:
            make_picture_check(clips[0] if len(clips) == 1 else max(clips[:2], key=os.path.getsize))

    if a.folder:
        zoom_preview(a, folder)                      # 2026-12-08: --folder runs (the copy branch above does its own)

    # 1b. camera-start offset into this match folder's .json copy (2026-10-14)
    if a.offset is None and not results.get("offset_suggestion"):
        announce_offset(folder)                      # --folder runs / copies too fast for the loop above
    resolve_offset(a, folder)
    if a.other_scorer and not a.export_only:          # 2026-11-22 (#13): folder copy only, never the Drive original
        import glob as _g
        for jp_ in _g.glob(os.path.join(folder, "*.json")) + _g.glob(os.path.join(folder, "*.original.txt")):
            try:
                d_ = json.load(open(jp_, encoding="utf-8")); d_["otherScorer"] = True
                json.dump(d_, open(jp_, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
            except Exception as e:
                results["other_scorer_error"] = repr(e)[:200]
        st("scorer: someone else's phone - phone check off, sync check allows their tap timing")

    # 1b2. 2026-11-09 (Nov 8 Lakeview): a set started by mistake at the end (no point scored, only the
    # 0-0 "start set" tap) is dropped from this folder's .json copy (and its .original.txt) - never the Drive file
    if not a.export_only:
        msg = drop_empty_last_sets(folder)
        if msg:
            st(msg)
            results["empty_sets"] = msg

    # 1c. 2026-10-26: camera stops (in or between sets) -> points placed on the camera timeline from
    # clock times, gaps + CAMERA TECHNICAL DIFFICULTY wipes written into the folder's .json copy
    if not a.export_only:
        try:
            ct = subprocess.run([PY, "-W", "ignore", W + r"\camera-time.py", folder], cwd=W, env=UTF8,
                                capture_output=True, text=True, timeout=3600, creationflags=NOWIN)   # 2026-11-03: may measure from the video
            ct_lines = [l for l in (ct.stdout + ct.stderr).splitlines() if l.strip()]
            results["camera_time"] = ct_lines[-12:]
            for l in ct_lines:
                if l.startswith("CAMERA TIME") or l.startswith("FLAG"):
                    st(l)
        except Exception as e:
            results["camera_time_error"] = repr(e)
        # 2026-11-03 (the owner #3): did the picture change across a camera restart (other mode / profile)?
        try:
            pj = subprocess.run([PY, "-W", "ignore", W + r"\picture-joins.py", folder], cwd=W, env=UTF8,
                                capture_output=True, text=True, timeout=600, creationflags=NOWIN)
            pj_lines = [l for l in (pj.stdout + pj.stderr).splitlines() if l.startswith(("FLAG", "PICTURE"))]
            results["picture_joins"] = pj_lines[-10:]
            for l in pj_lines:
                st(l if l.startswith("FLAG") else "picture check: " + l[9:])
        except Exception as e:
            results["picture_joins_error"] = repr(e)

    # 2. Resolve (wait up to 10 min for the owner to open it)
    sys.path.append(r"C:\ProgramData\Blackmagic Design\DaVinci Resolve\Support\Developer\Scripting\Modules")
    os.environ.setdefault("RESOLVE_SCRIPT_LIB", r"C:\Program Files\Blackmagic Design\DaVinci Resolve\fusionscript.dll")
    for i in range(20):
        try:
            import DaVinciResolveScript as d
            if d.scriptapp("Resolve"):
                break
        except Exception:
            pass
        if i == 0:
            st("waiting for Resolve to be opened …")
        time.sleep(30)
    r = connect()

    # 2a'. 2026-11-24: no --event -> the event typed on the parents' web app for this day and these teams
    #      (event_lookup.py, read only; no internet / nothing found = as before). --event always wins.
    if not a.event and not a.no_event_lookup:
        found_ = None
        try:
            import glob as _gl
            from event_lookup import lookup as _lookup, full_name as _full
            js_ = [x for x in _gl.glob(os.path.join(folder, "*.json"))]
            d_ = json.load(open(js_[0], encoding="utf-8")) if len(js_) == 1 else {}
            if d_.get("date") and d_.get("team1"):
                found_ = _lookup(d_["date"], d_["team1"], d_.get("team2") or "")
        except Exception as e:
            results["event_lookup_error"] = repr(e)
        if found_:
            a.event = _full(found_)
            results["event_source"] = "web app (" + (found_.get("from") or "") + ")"
            st("event from the web app: " + a.event)
        else:
            results["event_source"] = "none found on the web app"
            st("event: none found on the web app" + (" - asking" if a.ask_event else ""))

    # 2b. event name the owner gave after the start (2026-10-08)
    if a.ask_event and not a.event:
        for i in range(40):
            if os.path.exists(PENDING) and os.path.getmtime(PENDING) >= T_START - 5:
                ev = open(PENDING, encoding="utf-8").read().strip()
                a.event = None if ev.lower() in ("", "none", "no", "-") else ev
                results["event_pending"] = ev
                break
            if i == 0:
                st("waiting for the event name (event-pending.txt) …")
            time.sleep(15)
        else:
            results["event_pending"] = "no answer in 10 min — went on without an event"
        st("event: " + (a.event or "none"))

    # 2c. 2026-10-26: --export-only - the project is already set up (e.g. a --hold-export run)
    if a.export_only:
        pm = r.GetProjectManager()
        cur = pm.GetCurrentProject()
        if not cur or cur.GetName() != a.project:
            if cur and not cur.GetName().lower().startswith("untitled project"):   # 2026-11-22: no name box on a fresh Resolve
                pm.SaveProject()
            if not pm.LoadProject(a.project):
                stop(f"--export-only: couldn't open project {a.project!r}")
        st(f"export only: {a.project}")
        if a.picture:
            apply_picture_now(r, a.picture)
        export_tail(r, a, folder)
        return

    # 3. setup
    res = phase(r, "setup", a, folder)
    st("setup: " + last(res))
    if not res.get("ok") and a.rebuild:          # 2026-10-26: project already there -> next free vN
        txt_ = " ".join(map(str, res.get("log") or [])) + " " + str(res)
        m_ = re.search(r"a project called '([^']+)' already exists", txt_)
        if m_:
            a.project, vn_ = next_free_project(r, a.project or m_.group(1))
            st(f"rebuild: project exists — using {a.project}")
            res = phase(r, "setup", a, folder)
            st("setup: " + last(res))
            if res.get("ok") and not a.export_name:
                try:
                    ps_ = json.load(open(W + r"\prepare-state.json", encoding="utf-8"))
                    a.export_name = f'{ps_["date"]} {ps_["team1"]} vs {ps_["team2"]} - YouTube v{vn_}'
                except Exception as e:
                    results["rebuild_name_error"] = repr(e)
    if not res.get("ok"):
        stop("setup had problems — see run-match-result.json")
    # 2026-11-02: per-set score-timing check runs in the background (writes <folder>\sync-check.txt;
    # never changes anything - the owner: export with the best guess, flag in the approval)
    try:
        try:
            os.remove(os.path.join(folder, "sync-check.txt"))
        except OSError:
            pass
        subprocess.Popen([PY, W + r"\sync-check.py", folder], cwd=W, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, creationflags=0x08000000 | 0x00000008 | 0x00000200)
        st("sync check: started in the background (sync-check.txt)")
    except Exception as e:
        st(f"sync check: not started ({e!r})")
    try:                                      # 2026-11-22: automatic brightness per match - before the review stills
        import auto_bright as _ab
        ab_ = _ab.run(folder)
        if ab_:
            results["auto_bright"] = ab_
            if ab_.get("stops"):
                ab_["applied"] = apply_bright(r, ab_["slope"], ab_["power"])
            st(ab_["line"] + (f" - {ab_['applied']}" if ab_.get("applied") else "") + (f" ({ab_['secs']} s)" if ab_.get("secs") else ""))
    except Exception as e:
        st(f"brightness: as filmed (auto brightness failed: {e!r:.120})")
    try:                                      # 2026-11-02: per-clip picture fix right after setup (preview shows it)
        cf_ = apply_clip_fix(r)
        if cf_:
            st(cf_); results["clip_fix"] = cf_
    except Exception as e:
        st(f"*** clip fix failed: {e!r}")

    # 4. finish - 2026-10-27 (review row 3): starts as soon as the background work is ready
    # (checked every 3 s) instead of after a fixed 200 s + 45 s re-checks; finish() still checks itself
    t_bg = time.time()
    bg_seen = {}
    while not background_ready() and time.time() - t_bg < 20 * 60:
        bg_mark(bg_seen, t_bg)
        time.sleep(3)
    bg_mark(bg_seen, t_bg)
    results["background_wait_s"] = round(time.time() - t_bg)
    results["background_ready_s"] = bg_seen
    st("background ready after setup: " + (", ".join(f"{k} {v} s" for k, v in bg_seen.items()) or "all ready already")
       + f" (waited {results['background_wait_s']} s)")
    if a.crash_test and test:                        # 2026-11-22: real crash-recovery test (zz only)
        st("CRASH TEST: close Resolve now (waiting up to 15 min) - then reopen it from the Start menu")
        t_ct = time.time()
        while time.time() - t_ct < 15 * 60:
            try:
                wl = open(W + r"\resolve-watch.txt", encoding="utf-8").read()
            except Exception:
                wl = ""
            if "GONE" in wl or "FROZEN" in wl or "SLOW" in wl:     # quitting Resolve hangs ~1 min first
                st("CRASH TEST: Resolve is closed - going into finish (recovery should start)")
                break
            time.sleep(5)
    for i in range(60):
        res = phase(r, "finish", a, folder)
        if not res.get("waiting"):
            break
        time.sleep(5 if i < 12 else 30)
    st("finish: " + last(res))
    if not res.get("ok"):
        stop("finish had problems — see run-match-result.json")
    sheet, contact = res.get("sheet"), res.get("thumb_contact")

    # 5. approval images, small (made before the export so they're ready either way)
    small = OC + r"\approval-small"
    os.makedirs(small, exist_ok=True)
    try:
        if sheet and os.path.exists(sheet):
            results["sheet_small"] = shrink(sheet, small + r"\review-sheet-small.jpg", scale=0.35)
        if contact and os.path.exists(contact):
            results["contact_small"] = shrink(contact, small + r"\contact-small.jpg", width=960)
    except Exception as e:
        results["shrink_error"] = repr(e)
    # 5b. thumbnail (auto-picked) + approval kit (2026-10-08)
    try:
        info = json.load(open(W + r"\youtube-info.json", encoding="utf-8"))
        base = f'{info["date"]} {info["team1"]} vs {info["team2"]}'
        cand = OC + r"\thumb-candidates\cand.json"
        for i in range(24):                          # candidates finish in the background
            if os.path.exists(cand):
                break
            time.sleep(5)
        target = os.path.join(os.environ.get("PREP_OUT") or os.path.dirname(info["matchFile"]),
                              base + " - thumbnail.jpg")
        if a.folder and os.path.exists(target):       # re-run: never replace a thumbnail already made
            th = [target]
            tr = subprocess.CompletedProcess([], 0, "THUMBNAIL kept (already there): " + target, "")
        else:
            tr = subprocess.run([PY, W + r"\prep-upload.py", "thumbnail", "auto"], cwd=W,
                                env=dict(os.environ, PYTHONIOENCODING="utf-8"),
                                capture_output=True, text=True, timeout=180, creationflags=NOWIN)
            th = [l[11:].rsplit(" (candidate", 1)[0] for l in tr.stdout.splitlines() if l.startswith("THUMBNAIL: ")]
        results["thumbnail"] = th[0] if th else "FAILED " + (tr.stdout + tr.stderr)[-300:]
        appr = OC + r"\approval"
        os.makedirs(appr, exist_ok=True)
        import shutil
        kit = []
        for src in (sheet, th[0] if th else None, res.get("youtube_text")):
            if src and os.path.exists(src):
                shutil.copy2(src, appr); kit.append(appr + "\\" + os.path.basename(src))
        results["approval_kit"] = kit
        results["youtube_text"] = res.get("youtube_text")
        results["thumb_pick"] = [l for l in tr.stdout.splitlines() if l.startswith("THUMBNAIL")]
    except Exception as e:
        results["kit_error"] = repr(e)
    save()

    if a.hold_export:
        # 2026-10-09 (tournament mode): the summary is written here too, so a held run has its flags
        summary([f"folder: {folder}", "thumbnail: " + str(results.get("thumbnail")),
                 "approval kit: " + " | ".join(results.get("approval_kit", [])),
                 "event: " + (a.event or "none") + "   TAVO: " + ("on" if a.tavo else "off"),
                 "export: not started (--hold-export)"])
        st("RUN READY FOR PICTURE CHECK (export not started)")
        return

    # 5b'. 2026-10-19 (the owner "go"): the approval goes out NOW — the kit is ready — with an ESTIMATED
    # export end (scoreboard pictures ~1.5 + 0.12 min per video minute, then the export at ~0.6x the
    # video length; live scoreboard 0.95x; +5 min margin). The upload reminder re-checks export_status
    # and moves itself if the export runs long. The measured time follows as "EXPORT RUNNING".
    try:
        bj_ = json.load(open(W + r"\bookends.json", encoding="utf-8"))
        ps_ = json.load(open(W + r"\prepare-state.json", encoding="utf-8"))
        yi_ = json.load(open(W + r"\youtube-info.json", encoding="utf-8"))
        fr_ = (bj_["export_out"] - bj_["export_in"] + 1) - sum(c["in_frame"] - c["out_frame"] for c in bj_.get("cuts", []))
        mins_ = fr_ / 59.94 / 60
        try:
            live_ = a.live_scoreboard or open(W + r"\scoreboard-mode.txt", encoding="utf-8").read().strip().lower().startswith("live")
        except Exception:
            live_ = bool(a.live_scoreboard)
        est_min = (0 if live_ else 1.5 + 0.12 * mins_) + mins_ * (0.95 if live_ else 0.6) + 5
        e_ = time.time() + est_min * 60
        z_ = time.strftime("%z", time.localtime(e_))
        eta0, eta0_iso = time.strftime("%H:%M", time.localtime(e_)), time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(e_)) + z_[:3] + ":" + z_[3:]
        name_ = a.export_name or f'{yi_.get("date", ps_["date"])} {ps_["team1"]} vs {ps_["team2"]} - YouTube'
        file0 = os.path.join(folder, name_ + ".mp4")
        results.update({"eta_iso": eta0_iso, "eta_how": "estimate"})
        save()
        summary([f"folder: {folder}",
                 f"export: {file0}  done ~{eta0} (estimate: scoreboard pictures first, then the export; eta_iso {eta0_iso})",
                 "thumbnail: " + str(results.get("thumbnail")),
                 "approval kit: " + " | ".join(results.get("approval_kit", [])),
                 "event: " + (a.event or "none") + "   TAVO: " + ("on" if a.tavo else "off"),
                 "picture: chosen next (export after the picture choice)"])
        st(f"RUN READY FOR APPROVAL — export not started yet (scoreboard pictures first), estimated done ~{eta0} "
           f"({eta0_iso}, estimate); file {file0}")
    except Exception as e:
        results["early_approval_error"] = repr(e)

    # 5c. picture choice (2026-10-08): wait up to 10 min for the owner's answer, else as filmed
    # waits only if Claude actually sent the owner the picture (picture-asked.txt written after this
    # run started) — an older run sheet that never sends it exports as filmed with no 10-min wait
    asked = W + r"\picture-asked.txt"
    fresh = lambda f: os.path.exists(f) and os.path.getmtime(f) >= T_START - 5
    if a.picture:                                    # 2026-10-26: chosen up front, no question
        apply_picture_now(r, a.picture)
    elif not a.no_picture_check and (fresh(asked) or fresh(PIC_PENDING)):
        txt = None
        # 2026-10-19 (the owner "go"): the scoreboard pictures are drawn during this wait (the picture
        # choice only changes the camera clips); the picture is applied once Resolve is free again
        sb = {"state": "waiting"}
        def sb_step():
            res_ = phase(r, "sb_prepare", a, folder)
            if len(results.get("sb_prepare", [])) > 4:
                results["sb_prepare"] = results["sb_prepare"][-4:]
            return res_
        t_wait = time.time()
        st("waiting for the picture choice (picture-pending.txt) — drawing the scoreboard pictures meanwhile …")
        while True:
            if os.path.exists(PIC_PENDING) and os.path.getmtime(PIC_PENDING) >= T_START - 5:
                txt = open(PIC_PENDING, encoding="utf-8").read(); break
            if time.time() - t_wait > 600:
                break
            t1 = time.time()
            if sb.get("state") in ("waiting", "busy"):
                sb = sb_step()
            time.sleep(max(1, min(15, sb.get("retry_s", 15)) - (time.time() - t1)))
        t2 = time.time()
        while sb.get("state") in ("waiting", "busy") and time.time() - t2 < 40 * 60:
            time.sleep(min(15, sb.get("retry_s", 5)))
            sb = sb_step()
        if sb.get("msg"):
            st(sb["msg"])
        choice = parse_choice(txt) if txt else ("option 1: as filmed (no answer in 10 min)",) + PIC_OPTIONS[1][1:] + ("top",)
        try:
            results["picture"] = apply_picture(r, choice)
        except Exception as e:
            results["picture"] = "FAILED " + repr(e)
            stop("picture tweak didn't apply — " + repr(e)[:150])
        st("picture: " + results["picture"])
        save()
    else:                                            # 2026-12-08: no picture question - the auto framing still applies
        try:
            import auto_zoom as _az
            if _az.enabled(folder):
                results["picture"] = apply_picture(r, ("option 1: as filmed",) + PIC_OPTIONS[1][1:] + ("top",))
                st("picture: " + results["picture"])
                save()
        except Exception as e:
            st(f"*** framing not applied ({e!r:.120})")

    export_tail(r, a, folder)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        results["crash"] = traceback.format_exc()[-1500:]
        stop("run-match crashed — see run-match-result.json")
