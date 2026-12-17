"""
Head start for one match (2026-11-23, speed review #2). run-tournament starts this, detached and at low priority, as
soon as a match's clips are copied (and its opponent name / stage are set), so that the match's later setup finds:
  1. its camera audio already read + loudness-measured   (fix-audio.py prepare -> <folder>\\_workflow\\audio-prep)
  2. its intro + FINAL-screen animations already rendered (hf-bookends render cache, one entry per match data)
Setup then only does audio pass 2 and the quick assembly: ~1-1.5 min of background wait instead of ~4.

    C:\\Python314\\python.exe prewarm.py "<match folder>" [--event "<event · stage>"] [--team2 "<name>"] [--offset S] [--age 15U] [--since <run start, epoch s>]
prewarm.txt: off = nothing; audio (default) = audio only; all = audio + animations (unreliable, see notes).

Never changes the match folder except _workflow\\audio-prep and _workflow\\prewarm\\ (a scratch copy: hard links of
the clips + copies of the .json files, so camera-time.py's placement can be run without touching the real copy).
Anything that fails here is only a lost head start: setup does the work the normal way.
One prewarm runs at a time (prewarm.lock). Log: prewarm-log.txt.
"""
import glob, json, os, shutil, subprocess, sys, time

W = r"C:\Users\YOURNAME\scoreboard-pipeline"
PY = r"C:\Python314\python.exe"
LOG = os.path.join(W, "prewarm-log.txt")
LOCK = os.path.join(W, "prewarm.lock")
NOWIN = 0x08000000
FPS = 60000 / 1001


def log(m):
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + m + "\n")


def lock():
    t0 = time.time()
    while True:
        try:
            fd = os.open(LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode()); os.close(fd)
            return True
        except FileExistsError:
            try:
                if time.time() - os.path.getmtime(LOCK) > 30 * 60:      # stale (a killed prewarm)
                    os.remove(LOCK); continue
            except OSError:
                pass
            if time.time() - t0 > 3 * 3600:
                return False
            time.sleep(5)


def age_split(d, age=None):
    """run-match's detect_age + apply_age on the scratch copy: "Eastview Shinobi 14u" -> team2 "Eastview Shinobi" +
    youtube-age.txt "14U" (the intro shows it), so the pre-rendered screens match setup's exactly"""
    import re
    jsons = [f for f in glob.glob(os.path.join(d, "*.json")) if not os.path.basename(f).startswith(("sync", "clip"))]
    if not age and len(jsons) == 1:
        t2 = str(json.load(open(jsons[0], encoding="utf-8")).get("team2") or "").strip()
        m_ = re.search(r"\s(\d{1,2})\s?[uU]$", t2)
        age = f"{m_.group(1)}U" if m_ else None
    if not age:
        return
    open(os.path.join(d, "youtube-age.txt"), "w", encoding="utf-8").write(age.strip())
    num = re.sub(r"\D", "", age)
    for jp in jsons + glob.glob(os.path.join(d, "*.original.txt")):
        try:
            m = json.load(open(jp, encoding="utf-8"))
            t2 = str(m.get("team2") or "")
            new = re.sub(r"\s" + num + r"\s?[uU]$", "", t2.rstrip()) if num else t2
            if new != t2 and new.strip():
                m["team2"] = new.rstrip()
                json.dump(m, open(jp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        except Exception:
            pass


def scratch(folder, event, team2=None, offset=None, age=None):
    """_workflow\\prewarm\\: hard links of the clips + the .json files, camera-time.py run there -> the json"""
    d = os.path.join(folder, "_workflow", "prewarm")
    shutil.rmtree(d, ignore_errors=True)
    os.makedirs(d)
    for f in glob.glob(os.path.join(folder, "DJI_*.MP4")):
        os.link(f, os.path.join(d, os.path.basename(f)))
    for pat in ("*.json", "*.original.txt"):
        for f in glob.glob(os.path.join(folder, pat)):
            if not os.path.basename(f).startswith(("sync", "clip")):
                shutil.copy2(f, d)
    if team2:                                     # run-tournament's --team2 (setup gets it in the real folder copy)
        for f in glob.glob(os.path.join(d, "*.json")):
            if not os.path.basename(f).startswith(("sync", "clip")):
                m = json.load(open(f, encoding="utf-8")); m["team2"] = team2
                json.dump(m, open(f, "w", encoding="utf-8"), ensure_ascii=False)
    age_split(d, age)                             # same order as setup: opponent name override -> age split -> offset
    if offset is not None:                        # run-tournament's per-match --offset: setup writes it before camera-time
        sys.path.insert(0, W)
        import offset_tools as ot
        ot.write_offset(d, float(offset))
    if event:
        open(os.path.join(d, "event.txt"), "w", encoding="utf-8").write(event)
    elif os.path.exists(os.path.join(folder, "event.txt")):
        shutil.copy2(os.path.join(folder, "event.txt"), d)
    r = subprocess.run([PY, "-W", "ignore", os.path.join(W, "camera-time.py"), d], cwd=W, capture_output=True,
                       text=True, encoding="utf-8", errors="replace", creationflags=NOWIN,
                       env=dict(os.environ, CT_NO_WIPES="1"))       # never redraw a shared wipe another match may use
    js = [f for f in glob.glob(os.path.join(d, "*.json")) if not os.path.basename(f).startswith(("sync", "clip"))]
    if len(js) != 1:
        raise RuntimeError(f"{len(js)} match .json files")
    return d, js[0], (r.stdout or "").strip().splitlines()[-1:] or ["camera-time: no output"]


def info_from(js, d):
    """what apply-match.lua writes as youtube-info.json: with timeBase 'camera' the video times are the json's t"""
    m = json.load(open(js, encoding="utf-8"))
    ev = [[round(float(e["t"]), 3), int(e.get("set") or 1), int(e.get("score1") or 0), int(e.get("score2") or 0),
           int(e.get("sets1") or 0), int(e.get("sets2") or 0)] for e in m["events"]]
    sets, seen = [], {}
    for e in ev:
        if e[1] not in seen:
            seen[e[1]] = len(sets); sets.append({"set": e[1], "start": 0.0 if not sets else e[0], "score1": 0, "score2": 0})
        sets[seen[e[1]]].update(score1=e[2], score2=e[3])
    fm = m.get("format") or {}
    fmt = {"code": str(fm.get("code", "")), "mode": str(fm.get("mode", "")), "pts": int(fm.get("pts") or 0),
           "decider": int(fm.get("decider") or 0)}
    clips = sorted(glob.glob(os.path.join(d, "DJI_*.MP4")))
    frames = 0
    for c in clips:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=nb_frames",
                            "-of", "csv=p=0", c], capture_output=True, text=True, creationflags=NOWIN)
        frames += int((r.stdout.strip().splitlines() or ["0"])[0] or 0)
    return {"team1": m.get("team1"), "team2": m.get("team2"), "date": m.get("date"), "matchFile": js, "fps": 59.94006,
            "end": round(frames / FPS, 3), "format": fmt, "result": m.get("result"),
            "forcedSets": m.get("forcedSets") or [], "sets": sets, "firstMatchPoint": None, "events": ev}


def wait_for_setup_renders(since):
    """never take the render slot from the match being set up now: wait until this tournament's latest setup has
    planned AND finished its own intro/FINAL (bookends-log.txt), then render in the gap before the next setup"""
    bl = os.path.join(W, "bookends-log.txt")
    t0 = time.time()
    while time.time() - t0 < 20 * 60:
        try:
            if os.path.getmtime(bl) < since:          # this tournament's first setup hasn't planned yet
                time.sleep(5); continue
            lines = open(bl, encoding="utf-8", errors="replace").read().splitlines()
            plan = max((i for i, l in enumerate(lines) if "PLAN OK" in l), default=-1)
            after = lines[plan + 1:]
            if plan >= 0 and any("SUMMARY READY" in l for l in after) and \
                    any(("INTRO READY" in l or "INTRO SKIPPED" in l) for l in after):
                return time.time() - t0
        except OSError:
            pass
        time.sleep(5)
    return time.time() - t0


def bookends(d, info, since=None):
    """make-bookends plan + the HyperFrames raw renders, with every shared file pointed at the scratch folder"""
    ip, pp = os.path.join(d, "youtube-info.json"), os.path.join(d, "bookends.json")
    json.dump(info, open(ip, "w", encoding="utf-8"), ensure_ascii=False)
    g = {"__name__": "mb_prewarm"}
    exec(open(os.path.join(W, "make-bookends.py"), encoding="utf-8").read(), g)
    g["INFO"], g["PLAN"], g["LOG"] = ip, pp, os.path.join(d, "bookends-log.txt")
    g["plan"]()
    p = json.load(open(pp, encoding="utf-8"))
    h = {"__name__": "hf_prewarm"}
    exec(open(os.path.join(W, "hf-bookends.py"), encoding="utf-8").read(), h)
    h["INFO_PATH"] = ip
    h["PREWARM"] = True                               # renders only while no setup render is running (hf-bookends)
    lg = lambda msg: log("  " + msg)
    if since:
        w = wait_for_setup_renders(since)
        if w > 5:
            log(f"  waited {w:.0f} s for the current setup's own animations")
    done = []
    for kind in ("summary", "intro"):
        if kind == "intro" and not (p.get("intro") or {}).get("enabled"):
            continue
        tdir = os.path.join(h["HF"], "team-intro" if kind == "intro" else "team-final")
        t0 = time.time()
        for attempt in (1, 2):                        # same policy as setup: one retry after 20 s
            try:
                h["_raw"](kind, h["build_data"](kind, p, g["logo_for"], tdir), lg)
                done.append(f"{kind} {time.time() - t0:.0f} s" + (" (2nd try)" if attempt == 2 else ""))
                break
            except Exception as e:
                log(f"  {kind}: render try {attempt} failed: {' '.join(str(e).split())[-700:]}")
                if attempt == 2:
                    done.append(f"{kind} NOT pre-rendered")
                else:
                    time.sleep(20)
    for f in glob.glob(os.path.join(h["RAW"], "_busy-*.txt")):   # markers this head start kept through a retry
        try:
            if open(f).read().strip() == str(os.getpid()):
                os.remove(f)
        except OSError:
            pass
    return done


def main(folder, event, team2=None, offset=None, age=None, since=None):
    t0 = time.time()
    if not lock():
        log(f"{folder}: no turn within 3 h - skipped"); return 1
    try:
        log(f"PREWARM {os.path.basename(folder)} (waited {time.time() - t0:.0f} s for its turn)")
        t1 = time.time()
        env = dict(os.environ, FIX_AUDIO_LOG=os.path.join(W, "prewarm-audio-log.txt"))
        r = subprocess.run([PY, os.path.join(W, "fix-audio.py"), "prepare", folder], cwd=W, env=env, creationflags=NOWIN)
        log(f"  audio: {'read + measured' if r.returncode == 0 else 'NOT prepared (setup does it)'} in {time.time() - t1:.0f} s")
        try:
            mode = ""
            try:
                mode = open(os.path.join(W, "prewarm.txt"), encoding="utf-8").read().strip().lower()
            except OSError:
                pass
            if not mode.startswith("all"):
                # 2026-11-23: animations OFF by default - HyperFrames cancels a render when the next match's setup
                # starts (4 of 5 tests), which is exactly when a head-start render runs; audio stays (verified identical)
                log("  animations: not pre-rendered (prewarm.txt is not 'all') - setup draws them as before")
                raise StopIteration
            d, js, ct = scratch(folder, event, team2, offset, age)
            log("  " + ct[0][:160])
            done = bookends(d, info_from(js, d), since)
            log("  animations ready: " + ", ".join(done))
        except StopIteration:
            pass
        except Exception as e:
            log(f"  animations NOT pre-rendered (setup does them): {' '.join(repr(e).split())[-700:]}")
        finally:
            shutil.rmtree(os.path.join(folder, "_workflow", "prewarm"), ignore_errors=True)
        log(f"PREWARM DONE {os.path.basename(folder)} in {time.time() - t0:.0f} s")
        return 0
    finally:
        try:
            os.remove(LOCK)
        except OSError:
            pass


if __name__ == "__main__":
    a = sys.argv[1:]
    ev = a[a.index("--event") + 1] if "--event" in a else ""
    t2 = a[a.index("--team2") + 1] if "--team2" in a else None
    off = a[a.index("--offset") + 1] if "--offset" in a else None
    ag = a[a.index("--age") + 1] if "--age" in a else None
    since = float(a[a.index("--since") + 1]) if "--since" in a else None
    sys.exit(main(a[0], ev, t2, off, ag, since))
