"""
run-tournament.py — tournament mode (2026-10-09, the owner approved the plan).

Several matches from one day (different gyms) in ONE run, around the normal single-match chain:

  0. free space on E: first (card footage + every export + margin). Not enough -> stops and says
     how many GB are short. Never deletes anything.
  1. picture check for every match straight from the card (one row per match, options 1-4 across)
     -> _overlay_check\\tournament\\picture-check.jpg, status "PICTURE CHECK READY"
  2. copies the card once: copy-card.py --match <file> for each of the day's scorekeeper files
     (each match's clips into its own "<date> <HHMM> vs <Opponent>" folder)
  3. event asked once (--event, or --ask-event -> event-pending.txt), used for every match
  4. setup + finish per match = run-match.py --folder <f> --hold-export --no-picture-check
     (one Resolve project per match, exactly like a single match)
  5. ONE approval kit: _overlay_check\\tournament\\approval\\ (combined review sheet = one row per match:
     review sheet + thumbnail; plus every thumbnail + YouTube text) -> "APPROVAL KIT READY"
  6. ONE picture answer (picture-pending.txt): "all 3", "3", "1:3, 2:4 bottom",
     "1:1, 2:z=1.08 s=1.04 p=0.9 a=top" (unlisted matches -> the plain answer if there is one, else as filmed)
  7. exports one after another (open project -> picture tweak -> export -> wait for EXPORT OK -> next),
     finish time per match measured on the real render speed. After the first measurement:
     "TOURNAMENT READY FOR APPROVAL". Each finished export: "match <n> EXPORT OK: <file>".
  8. TAVO files (only --tavo / --tavo 1,3) AFTER all YouTube exports (both use the graphics card)

    PY run-tournament.py [--date YYYY-MM-DD] [--event "OVA Tournament" | --ask-event] [--tavo [1,3]]
                         [--offset 5 | --offset "1:5,3:2"]
    PY run-tournament.py --folders "<folder 1>" "<folder 2>" ...     (skip the card copy: re-runs, tests)
         --offset      (2026-10-14) camera was already recording N s before START (positive = early):
                       "5" = every match, "1:5,3:2" = per match (same style as the picture answer). Written
                       into each match FOLDER's copy of the .json only (run-match.py --offset). Without it, a
                       measured gap > 3 s is announced before the copy ("OFFSET SUGGESTED" +
                       tournament-offset-suggestion.txt) and Claude asks the owner; the answer arrives as
                       offset-pending.txt ("yes" = all suggested, "1:5, 3:2", "all 5", "no"), waited for up to
                       10 min after the copy only if Claude wrote offset-asked.txt. Never applied without --offset or an answer.
         --resume      a match whose folder already has _workflow\\ (setup + finish done) isn't set up
                       again; a match whose export file already exists isn't exported again
         --test        zz names: project + export "zz tournament <n>" (test folders only)
         --dry-run     space check + match list + picture check, nothing else
    PY run-tournament.py thumbnail <match n> <candidate n>   another thumbnail for one match

Files: tournament-status.txt (one line per step; last line = state), tournament-summary.txt (one line
per match: project, file, finish time, thumbnail, text, picture + FLAG lines), tournament-result.json,
tournament-log.txt (copy logs). The background upload pump sends checked exports one at a time.
Single-match days don't use this file at all.
"""
import argparse, datetime as dt, glob, importlib.util, json, os, re, shutil, subprocess, sys, threading, time, traceback

W = r"C:\Users\YOURNAME\scoreboard-pipeline"
PY = r"C:\Python314\python.exe"
OC = W + r"\_overlay_check"
T = OC + r"\tournament"
TSTATUS = W + r"\tournament-status.txt"
TSUMMARY = W + r"\tournament-summary.txt"
TRESULT = W + r"\tournament-result.json"
TLOG = W + r"\tournament-log.txt"
PENDING = W + r"\event-pending.txt"
ROOT = r"E:\Volleyball Matches"
YT_GB_H, TAVO_GB_H = 29.0, 13.5         # same as prepare-match.py (2026-10-26: 60M preset, 4K H.265 TAVO)
COPY_S_PER_GB = 7.5      # 2026-11-09: Nov 8 copied 70.5 GB in 8 min 28 s, verified (138 MB/s, SanDisk Extreme); was 12.5
NOWIN = 0x08000000
UTF8 = dict(os.environ, PYTHONIOENCODING="utf-8", VB_ALERT_PARENT="1")   # 2026-11-22: run-match children leave the alert to us
T_START = time.time()
R = {"matches": []}
MS = R["matches"]
sys.path.insert(0, W)
import offset_tools as ot                      # 2026-10-14: camera-start offset (see --offset)
T_OFF_SUGGEST = W + r"\tournament-offset-suggestion.txt"


_IO_LOCK = threading.RLock()                   # 2026-11-22: the upload-pump thread writes status too


class Stop(Exception):
    pass


ONE = {"on": False, "args": None}     # 2026-11-22 (FIXES-TODO #25-29): --one-shot = no approval, no questions, restarts itself
UPLOG = W + r"\uploaded-log.txt"      # yt-upload.py writes every finished upload here (a restart never uploads twice)
RESTART_MAX = 2


HOLD_SINCE_FILE = W + r"\tournament-hold-since.txt"


def hold_since(a):
    """2026-12-05 (Codex review): upload-hold.txt counts from the start of THIS tournament run - a self-restart or a
    manual --resume must not silently drop a hold the owner wrote before it. A fresh (non-resume) start writes its start
    time to tournament-hold-since.txt; every --resume reads it back."""
    if not a.resume:
        if not getattr(a, "dry_run", False):         # a dry run must not move the origin of a run in progress
            try:
                open(HOLD_SINCE_FILE, "w", encoding="utf-8").write(f"{T_START:.0f}\n")
            except OSError:
                pass
        return T_START
    try:
        t_ = float(open(HOLD_SINCE_FILE, encoding="utf-8").read().split()[0])
        if t_ <= T_START:
            return t_
    except (OSError, ValueError, IndexError):
        pass
    return T_START - 24 * 3600                       # origin unknown: keep any hold from the last day (fail closed)


def ready_word():
    return "TOURNAMENT KIT READY (FYI - one-shot, uploads go by themselves)" if ONE["on"] else "TOURNAMENT READY FOR APPROVAL"


def up_done(m):
    """2026-12-05: this match is out of the way for the upload order (uploaded, or a test run that never uploads)"""
    u = str(m.get("upload") or "")
    return u.startswith("http") or u.startswith("test")


def receipt(path):
    """2026-12-05 (Codex review): ("found", url) / ("absent", None) / ("unknown", None) - one read of the upload
    receipt log. "unknown" (log there but unreadable) must block an upload: it may already be on YouTube."""
    try:
        url = _receipt_url(path)
        return ("found", url) if url else ("absent", None)
    except FileNotFoundError:
        return "absent", None
    except OSError:
        return "unknown", None


def uploaded_url(path):
    try:
        return _receipt_url(path)
    except OSError:
        return None


def _receipt_url(path):
    """Identify an export by its full path; pool/playoff files can have the same basename. Raises OSError if the
    receipt log can't be read (FileNotFoundError = no upload yet)."""
    target = os.path.normcase(os.path.abspath(path or ""))
    name = os.path.basename(path or "").lower()
    with open(UPLOG, encoding="utf-8") as f:
        rows = [line.rstrip("\n").split("\t") for line in f]
    for x in reversed(rows):
        if len(x) >= 4 and os.path.normcase(os.path.abspath(x[3])) == target:
            return x[2]
    # Old records contain only a basename. Use them only when that name identifies one match.
    same_name = [m for m in MS if os.path.basename(m.get("export_file") or "").lower() == name]
    if len(same_name) <= 1:
        for x in reversed(rows):
            if len(x) == 3 and x[1].lower() == name:
                return x[2]
    return None



def one_shot_restart(reason):
    """one-shot: a stop is retried by the run itself - Resolve started again if it's gone (never force-closed), then the
    same run with --folders (copied matches) --resume. Waits for the child, so the caller (zz-test / Claude) sees the end."""
    a = ONE["args"]
    if not ONE["on"] or a is None or a.restart_n >= RESTART_MAX or reason.startswith("pre-flight") or "--test only" in reason \
            or "--winner:" in reason:
        return
    PUMP_STOP.set()
    p_ = UPCUR.get("proc")
    t0 = time.time()
    while p_ is not None and p_.poll() is None and time.time() - t0 < 45 * 60:   # never cut an upload short
        time.sleep(10)
    try:
        import preflight as _pf
        if not _pf.resolve_info()[0] or not _pf.scripting_ok():
            _pf.start_resolve(st)
    except Exception as e:
        tlog("restart: start_resolve error " + repr(e)[:200])
    args, skip = [], False
    for x in sys.argv[1:]:
        if skip:
            if x.startswith("--"):
                skip = False
            else:
                continue
        if x in ("--folders", "--restart-n"):
            skip = True; continue
        if x == "--resume":
            continue
        args.append(x)
    done = [m["folder"] for m in MS if m.get("folder")]
    if done and len(done) == len(MS):
        args = args + ["--folders", *done]
    elif R.get("date") and "--date" not in args:
        args += ["--date", R["date"]]
    args += ["--resume", "--restart-n", str(a.restart_n + 1)]
    try:
        with open(TSTATUS, encoding="utf-8") as f, open(W + r"\tournament-status-history.txt", "a", encoding="utf-8") as h:
            h.write(f.read() + "\n")
    except OSError:
        pass
    st(f"ONE-SHOT RESTART {a.restart_n + 1} of {RESTART_MAX} in 30 s (status so far kept in tournament-status-history.txt)")
    time.sleep(30)
    rc = subprocess.run([PY, W + r"\run-tournament.py"] + args, cwd=W, env=dict(os.environ, PYTHONIOENCODING="utf-8"),
                        creationflags=NOWIN).returncode
    os._exit(rc)


def mod(name, file):
    spec = importlib.util.spec_from_file_location(name, os.path.join(W, file))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def st(msg, first=False):
  with _IO_LOCK:
    if first:                                        # 2026-11-09 (review finding 18): an old file can't pass for today's
        msg += time.strftime("  [run date %Y-%m-%d]")
    with open(TSTATUS, "w" if first else "a", encoding="utf-8") as f:
        f.write(time.strftime("%H:%M:%S ") + msg + "\n")


def tlog(msg):
    with open(TLOG, "a", encoding="utf-8") as f:
        f.write(msg.rstrip() + "\n")


def save():
    with _IO_LOCK, open(TRESULT, "w", encoding="utf-8") as f:
        json.dump(R, f, indent=1, ensure_ascii=False, default=str)


def fresh(f):
    return os.path.exists(f) and os.path.getmtime(f) >= T_START - 5


def hm(t):
    return time.strftime("%H:%M", time.localtime(t))


def iso(t):
    z = time.strftime("%z", time.localtime(t))
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(t)) + z[:3] + ":" + z[3:]


def bright_of(m):
    try:
        return json.load(open(os.path.join(m.get("folder") or "", "_workflow", "auto-bright.json"), encoding="utf-8"))
    except Exception:
        return None


def write_summary(extra=()):
    L = [time.strftime("written %Y-%m-%d %H:%M")] + list(extra)   # 2026-11-09 (review finding 18)
    L.append(f"tournament: {R.get('date')} — {len(MS)} matches — event: {R.get('event') or ('per match' if any(m.get('event_full') or m.get('event_web') for m in MS) else 'none')} — "
             f"TAVO: {R.get('tavo_list') or 'off'}")
    for m in MS:
        L.append(f"match {m['n']}: {m.get('hhmm', '')} vs {m.get('team2')} | project '{m.get('project')}' | "
                 f"file '{m.get('export_file')}' | export: {m.get('export_state', 'not started')} | "
                 f"done ~{m.get('eta', '?')} (eta_iso {m.get('eta_iso')}, {m.get('eta_how', '-')}) | "
                 f"thumbnail '{m.get('thumbnail')}' | text '{m.get('text')}' | picture: {m.get('picture', '-')}"
                 + (f" | TAVO: {m['tavo_state']}" if m.get("tavo_state") else ""))
        for fl in m.get("flags", []):
            L.append(f"  match {m['n']} FLAG: {fl}")
        if m.get("offset_note"):
            L.append(f"  match {m['n']} OFFSET: {m['offset_note']}")
        ab = bright_of(m)                                  # 2026-11-22: automatic brightness, one line per match
        if ab:
            L.append(f"  match {m['n']} {ab.get('line', '')}")
    if R.get("kit"):
        L.append("approval kit: " + " | ".join(R["kit"]))
    if R.get("claude_sheet"):
        L.append("claude sheet: " + R["claude_sheet"])          # 2026-11-09: the one image Claude reads
    with open(TSUMMARY, "w", encoding="utf-8") as f:
        f.write("\n".join(L) + "\n")



def start_archive(say):
    """2026-11-22 (FIXES-TODO #11): the copy to J: after the last export - shared code in auto_upload.py"""
    import auto_upload as _au
    _au.start_archive(say, PY, W)


def rerun_hint():
    """2026-11-22 (#6/#7): the exact rerun command - --folders for every match already copied to E:"""
    keep, skip = [], False
    for x in sys.argv[1:]:
        if skip:
            if x.startswith("--"):
                skip = False
            else:
                continue
        if x in ("--folders",):
            skip = True; continue
        if x in ("--resume", "--date"):
            skip = x == "--date"; continue
        keep.append(f'"{x}"' if " " in x else x)
    done = [m["folder"] for m in MS if m.get("folder")]
    if done and len(done) == len(MS):
        return "run-tournament.py --folders " + " ".join(f'"{f}"' for f in done) + " --resume " + " ".join(keep)
    return "run-tournament.py --resume " + " ".join(keep) + (f" --date {R['date']}" if R.get("date") else "") + \
        "   (copied matches are skipped by their .sha1 files)"


def tstop(reason):
    try:                                             # 2026-11-22 (#6): name the cause + the exact rerun command
        import alert as _al
        cause = _al.resolve_cause((R.get("crash") or "") + reason)
        if cause and cause not in reason:
            reason = cause + " - " + reason
        if "rerun:" not in reason and "--test only" not in reason and not reason.startswith("pre-flight"):
            reason = reason.replace(" — rerun: run-tournament.py --folders … --resume", "") + " — rerun: " + rerun_hint()
    except Exception:
        _al = None
    save()
    try:
        write_summary(["TOURNAMENT STOPPED: " + reason])
    except Exception:
        pass
    if ONE["on"] and ONE["args"] is not None and ONE["args"].restart_n < RESTART_MAX and not reason.startswith("pre-flight") \
            and "--test only" not in reason and "--winner:" not in reason:
        st("ONE-SHOT: stopped (" + reason[:240] + ") - restarting by itself")
        one_shot_restart(reason)
    st("TOURNAMENT STOPPED: " + reason)
    try:                                             # 2026-11-22 (#1): sound + PC pop-up + phone push
        os.environ.pop("VB_ALERT_PARENT", None)
        _al.alert("Volleyball tournament STOPPED", reason[:300])
    except Exception:
        pass
    sys.exit(1)


def duration(path):
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                           capture_output=True, text=True, timeout=30, creationflags=NOWIN)
        return float(r.stdout.strip())
    except Exception:
        return 0.0


def naive(iso):
    """clock time as PC local time (camera / iPhone clip names are PC local time). 2026-12-17 (an away tournament lesson): the
    scorekeeper writes its own time zone (-08:00 away from home) - dropping it put every match 3 h away from its clips
    when travelling. At home this is the same as before."""
    d = dt.datetime.fromisoformat(iso)
    return d.astimezone().replace(tzinfo=None) if d.tzinfo else d


def wall(iso):
    """the scorekeeper's own wall-clock time (folder names / labels: "1100 vs ..." = 11:00 where the match was)"""
    return dt.datetime.fromisoformat(iso).replace(tzinfo=None)


def label(mj):
    hhmm = wall(mj["startedAt"]).strftime("%H:%M") if mj.get("startedAt") else ""
    return hhmm, mj.get("team2", "Opponent")


# ---------------------------------------------------------------- matches
def matches_from_card(a):
    cc = mod("copy_card", "copy-card.py")
    js = sorted(glob.glob(os.path.join(cc.DRIVE_DIR, "*.json")), key=os.path.getmtime, reverse=True)
    if not js:
        tstop(f"no scorekeeper files in {cc.DRIVE_DIR} (is Google Drive for desktop running?)")
    docs = []
    for j in js[:60]:
        try:
            docs.append((j, json.load(open(j, encoding="utf-8"))))
        except Exception:
            pass
    other = [mj.get("team1") for _, mj in docs if not cc.team_matches(mj.get("team1"), a.team)]
    docs = [(j, mj) for j, mj in docs if cc.team_matches(mj.get("team1"), a.team)]   # 2026-11-09: shared Drive folder
    if not docs:
        tstop(f"no scorekeeper files for team '{a.team}' in {cc.DRIVE_DIR}")
    if other:
        st(f"left out {len(other)} match file(s) of other teams ({', '.join(sorted({str(t) for t in other}))})")
    date = a.date or docs[0][1].get("date")
    seen = {}
    for j, mj in docs:                                     # newest first: a re-saved file wins
        if mj.get("date") == date:
            seen.setdefault(mj.get("startedAt") or j, (j, mj))
    day = sorted(seen.values(), key=lambda x: x[1].get("startedAt") or "")
    if not day:
        tstop(f"no scorekeeper files for {date}")
    srcs = cc.find_sources()
    if not srcs:
        tstop("no camera card found (no drive with DCIM\\...\\DJI_*.MP4) — is the card plugged in?")
    if len(srcs) > 1:
        tstop("more than one camera card plugged in: " + ", ".join(srcs))
    # 2026-12-17: clip names are PC local time - a late match while travelling (e.g. 9:30 PM three time zones west) is on the next
    # day in Toronto time, so take the PC-local dates of the day's recordings too
    dates = {date} | {naive(r["start"]).strftime("%Y-%m-%d") for _, mj_ in day for r in (mj_.get("recordings") or [])}
    clips = [c for c in cc.card_clips(srcs[0]) if c[0].strftime("%Y-%m-%d") in dates]
    # 2026-12-17 (iPhone): clips may still be on their way (Google Drive upload from a hotel, phone not plugged in yet).
    # One-shot waits for every match's first recording instead of stopping, bringing new clips in every 2 min (max 8 h).
    if ONE["on"] and srcs[0] == cc.IPHONE_CARD:
        def _missing(cl):
            out = []
            for n_, (_, mj_) in enumerate(day, 1):
                rs = mj_.get("recordings") or []
                if rs and not any(abs((c[0] - naive(rs[0]["start"])).total_seconds()) <= 300 for c in cl):
                    out.append(n_)
            return out
        miss, t_w, said = _missing(clips), time.time(), None
        while miss and time.time() - t_w < 8 * 3600:
            if said != miss:
                said = miss
                st("WAITING for the iPhone clips of match " + ", ".join(map(str, miss))
                   + " (plug the iPhone in, or upload to My Drive\\iPhone match clips) - checking every 2 min")
            time.sleep(120)
            try:
                sys.path.insert(0, W)
                import iphone_ingest as _ii
                m_ = _ii.run(use_usb=True, since_days=3, say=st)
                if m_:
                    st(m_)
            except Exception as e:
                st(f"iPhone check failed ({e!r:.100})")
            clips = [c for c in cc.card_clips(srcs[0]) if c[0].strftime("%Y-%m-%d") in dates]
            miss = _missing(clips)
        if miss:
            st("still no iPhone clips for match " + ", ".join(map(str, miss)) + " after 8 h - carrying on without them")
    if not clips:
        tstop(f"nothing on the card ({srcs[0]}) was recorded on {date}")
    # 2026-12-05: count only clips not already on E: (a --resume after the copy finished stopped on a false space shortage)
    # (an estimate: copy-card.py makes the exact per-folder check before it copies anything)
    have = {}
    for f in set(glob.glob(os.path.join(ROOT, date + "*", "*.MP4")) + glob.glob(os.path.join(ROOT, date + "*", "*.mp4"))):
        try:
            have.setdefault(os.path.basename(f).lower(), set()).add(os.path.getsize(f))
        except OSError:
            pass
    todo = [c for c in clips if os.path.getsize(c[2]) not in have.get(os.path.basename(c[2]).lower(), set())]
    if len(todo) < len(clips):
        st(f"{len(clips) - len(todo)} of {len(clips)} card clip(s) already on E: - not counted in the space check")
    R.update({"date": date, "card": srcs[0], "footage_gb": sum(os.path.getsize(c[2]) for c in todo) / 1e9,
              "hours": sum((c[1] - c[0]).total_seconds() for c in clips) / 3600})
    tol = dt.timedelta(minutes=5)
    for n, (j, mj) in enumerate(day, 1):
        hhmm, t2 = label(mj)
        m = {"n": n, "json": j, "team2": t2, "hhmm": hhmm, "pic_clip": None}
        recs = mj.get("recordings") or []
        try:                                               # 2026-10-14: camera-vs-START gap, same rule as copy-card.py
            m["json_offset"] = float(mj.get("offset") or 0.0)
            if recs:
                m["gap"] = ot.gap_from_clips([naive(r["start"]) for r in recs], [c[0] for c in clips])
        except Exception:
            pass
        if recs:
            s0 = naive(recs[0]["start"])
            ends = [naive(r["end"]) for r in recs if r.get("end")]
            e = max(ends) if ends else s0 + dt.timedelta(hours=3)
            mine = [c for c in clips if s0 - tol <= c[0] <= e + tol]
            if mine:
                m["pic_clip"] = mine[0][2] if len(mine) == 1 else max(mine[:2], key=lambda c: os.path.getsize(c[2]))[2]
            m["gb"] = sum(os.path.getsize(c[2]) for c in mine) / 1e9
        MS.append(m)


def matches_from_folders(a):
    hours, gb = 0.0, 0.0
    for n, f in enumerate(a.folders, 1):
        f = f.rstrip("\\")
        if not os.path.isdir(f):
            tstop(f"match folder not found: {f}")
        js = glob.glob(f + r"\*.json")
        clips = sorted(glob.glob(f + r"\DJI_*.MP4"))
        if not js or not clips:
            tstop(f"{f} needs a scorekeeper .json and DJI_ camera files")
        j = max(js, key=os.path.getmtime)
        mj = json.load(open(j, encoding="utf-8"))
        hhmm, t2 = label(mj)
        h = sum(duration(c) for c in clips) / 3600
        hours += h
        MS.append({"n": n, "json": j, "team2": t2, "hhmm": hhmm, "folder": f, "hours": h,
                   "gap": ot.read_gap(f), "json_offset": float(mj.get("offset") or 0.0),
                   "pic_clip": clips[0] if len(clips) == 1 else max(clips[:2], key=os.path.getsize)})
        R.setdefault("date", mj.get("date"))
    R.update({"footage_gb": 0.0, "hours": hours})


def space_check(a):
    free = shutil.disk_usage(os.path.splitdrive(ROOT)[0] + "\\").free / 1e9
    tav = R.get("tavo_list") or []
    exp = R["hours"] * YT_GB_H + (R["hours"] * TAVO_GB_H * len(tav) / max(1, len(MS)))
    need = R["footage_gb"] + exp + 3 * len(MS) + 10
    R["space"] = {"free": round(free), "need": round(need), "footage": round(R["footage_gb"]), "exports": round(exp)}
    st(f"space on E: {free:.0f} GB free, this tournament needs about {need:.0f} GB "
       f"(card {R['footage_gb']:.0f} + exports ~{exp:.0f} + margin)")
    if free < need:
        tstop(f"not enough space on E: — needs ~{need:.0f} GB, {free:.0f} GB free, {need - free:.0f} GB short. "
              "Nothing was copied, nothing was deleted. Move finished matches to the external drive first.")


# ---------------------------------------------------------------- picture check (one row per match)
def announce_offsets(a):
    """2026-10-14: before the copy (so it goes out with the picture check) — per match, the measured
    camera-vs-START gap and the suggested --offset. Nothing is applied here."""
    n = len(MS)
    try:
        explicit = parse_multi(a.offset, n) if a.offset else [None] * n
    except Exception:
        explicit = [None] * n
    sug = {}
    for m, ex in zip(MS, explicit):
        sg = None if ex is not None else ot.suggestion_from_gap(m.get("gap"), m.get("json_offset", 0.0))
        if sg:
            sug[m["n"]] = sg
    R["offset_suggestions"] = {str(k): v for k, v in sug.items()}
    try:
        os.remove(T_OFF_SUGGEST)
    except OSError:
        pass
    if sug:
        with open(T_OFF_SUGGEST, "w", encoding="utf-8") as f:
            json.dump(R["offset_suggestions"], f)
        st("CAMERA START: " + "; ".join(
            f"match {k} ({MS[k - 1]['hhmm']} vs {MS[k - 1]['team2']}): {v['text']} -> --offset {ot.fmt(v['offset'])}"
            for k, v in sug.items())
           + " — handled automatically from the camera clock (2026-11-02), no answer needed")
    save()


def resolve_offsets(a):
    """After the copy: each match's --offset, if given. m['offset'] -> run-match --offset."""
    n = len(MS)
    ex_txt = parse_multi(a.offset, n) if a.offset else [None] * n
    explicit = []
    for x in ex_txt:
        if x is None:
            explicit.append(None)
            continue
        v, note = ot.parse_answer(x, None)
        if v is None and note != "no":
            tstop(f"--offset not understood: {a.offset!r} (use 5, or 1:5,3:2)")
        explicit.append(0.0 if v is None else v)
    # 2026-11-22 (audit A2): the offset question (offset-asked/-pending.txt, last used 2026-10-25) was removed -
    # camera-time places the scores by the camera clock; --offset stays for re-applies
    for m, ex in zip(MS, explicit):
        if a.resume and m.get("folder") and os.path.exists(os.path.join(m["folder"], "_workflow", "prepare-state.json")):
            continue                                       # already set up: the scores are placed, leave them
        if ex is not None:
            m["offset"], m["offset_note"] = ex, f"{ot.fmt(ex)} s (--offset)"
    save()


def parse_multi(txt, n):
    """'all 3' / '3' -> every match; '1:3, 2:4 bottom' -> per match; others -> the plain part or None"""
    if not txt or not txt.strip():
        return [None] * n
    t = re.sub(r"(?i)^\s*all\b\s*[:=]?\s*", "", txt.strip())
    parts = re.split(r"(?i)(?:^|[,;\n\s])\s*(?:match\s*|m|#)?(\d+)\s*:", t)
    default = parts[0].strip(" ,;\n") or None
    per = {}
    for k in range(1, len(parts) - 1, 2):
        per[int(parts[k])] = parts[k + 1].strip(" ,;\n")
    return [per.get(i, default) for i in range(1, n + 1)]


# ---------------------------------------------------------------- per match: kit, frames
def out_dir(m):
    return os.environ.get("PREP_OUT") or m["folder"]


def collect_kit(m, rm=None):
    snap = os.path.join(m["folder"], "_workflow")
    info = json.load(open(os.path.join(snap, "youtube-info.json"), encoding="utf-8"))
    stt = json.load(open(os.path.join(snap, "prepare-state.json"), encoding="utf-8"))
    bj = json.load(open(os.path.join(snap, "bookends.json"), encoding="utf-8"))
    base = f'{info["date"]} {info["team1"]} vs {info["team2"]}'
    od = out_dir(m)
    m.update({"project": stt["project"], "base": base,
              "sheet": os.path.join(od, base + " - review sheet.jpg"),
              "thumbnail": os.path.join(od, base + " - thumbnail.jpg"),
              "text": os.path.join(od, base + " - YouTube text.txt")})
    m.setdefault("flags", bj.get("flags", []))
    name = m.get("export_name") or f'{info.get("date", stt["date"])} {stt["team1"]} vs {stt["team2"]} - YouTube'
    saved_export = stt.get("export_file")
    if (not m.get("export_name") and saved_export
            and os.path.normcase(os.path.dirname(os.path.abspath(saved_export))) == os.path.normcase(os.path.abspath(m["folder"]))):
        name = os.path.splitext(os.path.basename(saved_export))[0]
        m["export_name"] = name
    m["export_file"] = os.path.join(m["folder"], name + ".mp4")
    cuts = bj.get("cuts") or []
    m["frames"] = (bj["export_out"] - bj["export_in"] + 1) - sum(c["in_frame"] - c["out_frame"] for c in cuts)
    m["fps"] = bj.get("fps", 59.94)
    m["parts"] = bool(cuts)
    md = T + rf"\m{m['n']}"
    os.makedirs(md, exist_ok=True)
    if os.path.exists(m["sheet"]):
        from PIL import Image
        im = Image.open(m["sheet"]).convert("RGB")
        w = int(im.width * 0.35)
        im.resize((w, round(im.height * w / im.width)), Image.LANCZOS).save(md + r"\review-sheet-small.jpg", quality=85)
        m["sheet_small"] = md + r"\review-sheet-small.jpg"



def per_match(spec, n):
    """2026-10-26: "1-4:Pool Play,5:Play Off" / "2:Name" / "all:Name" -> {match n: value}"""
    out = {}
    for part in (spec or "").split(","):
        if ":" not in part:
            continue
        k, v = part.split(":", 1)
        k, v = k.strip().lower(), v.strip()
        if k == "all":
            keys = range(1, n + 1)
        elif "-" in k:
            a_, b_ = k.split("-", 1); keys = range(int(a_), int(b_) + 1)
        else:
            keys = [int(k)]
        for i in keys:
            if 1 <= i <= n:
                out[i] = v
    return out


def web_event(a):
    """2026-11-24: no --event -> each match's event (and stage, when --stage wasn't given) from the parents' web app
    (event_lookup.py, read only). One event for the day -> R["event"]; different ones -> per match (m["event_web"]).
    Nothing found / no internet -> as before (no event, or the --ask-event question)."""
    try:
        from event_lookup import lookup
    except Exception as e:
        st(f"event lookup unavailable ({e!r})")
        return
    found, stages = {}, {}
    for m in MS:
        try:
            d = json.load(open(m["json"], encoding="utf-8"))
            f = lookup(R.get("date") or d.get("date"), d.get("team1") or "", m.get("team2") or d.get("team2") or "")
        except Exception:
            f = None
        if f:
            found[m["n"]] = f["ev"]
            if f.get("st"):
                stages[m["n"]] = f["st"]
    if not found:
        st("event: none found on the web app")
        return
    evs = sorted(set(found.values()), key=lambda e: -list(found.values()).count(e))
    if len(evs) == 1:
        R["event"] = evs[0]
        st(f"event from the web app: {evs[0]}" + ("" if len(found) == len(MS) else f" (found for matches {', '.join(map(str, sorted(found)))}; used for all)"))
    else:
        for m in MS:
            if m["n"] in found:
                m["event_web"] = found[m["n"]]
        st("events from the web app: " + ", ".join(f"{n}) {e}" for n, e in sorted(found.items())))
    R["event_source"] = "web app"
    if stages and not a.stage:                            # --stage from the owner always wins
        a.stage = ",".join(f"{n}:{v}" for n, v in sorted(stages.items()))
        st("stages from the web app: " + ", ".join(f"{n}) {v}" for n, v in sorted(stages.items())))
    if R.get("event"):
        a.ask_event = False                                   # known: nothing to ask
    save()


def ev_of(m):
    """the event for this match: its own (web app, different events that day) or the day's"""
    return m.get("event_web") or R.get("event")


def apply_overrides(a, only=None):
    """2026-10-26 (after the MYVB tournament): per-match opponent name (into the match FOLDER's .json copy
    only, never the Drive original) and per-match stage label (event.txt = "<event> \u00b7 <stage>")."""
    t2s, stages = per_match(a.team2, len(MS)), per_match(a.stage, len(MS))
    for m in (only if only is not None else MS):
        if m["n"] in t2s:
            js = [x for x in glob.glob(os.path.join(m["folder"], "*.json"))]
            if len(js) != 1:
                tstop(f"--team2: match {m['n']} folder has {len(js)} .json files")
            d = json.load(open(js[0], encoding="utf-8"))
            d["team2"] = t2s[m["n"]]
            json.dump(d, open(js[0], "w", encoding="utf-8"), ensure_ascii=False)
            m["team2"] = t2s[m["n"]]
            st(f"match {m['n']}: opponent name set to {m['team2']} (folder copy only)")
        if m["n"] in stages:
            m["event_full"] = (ev_of(m) + " \u00b7 " + stages[m["n"]]) if ev_of(m) else stages[m["n"]]
            st(f"match {m['n']}: event {m['event_full']}")
    save()

COPY = {}                                         # 2026-10-26 perf: match n -> {"ev": Event, "log": [...]}


OFFSETS_READY = threading.Event()


def start_prewarm(a, m, folder):
    """2026-11-23 (speed review #2): head start for a later match (audio read + measured, intro/FINAL pre-rendered),
    detached, low priority, one at a time (prewarm.py). Match 1's setup starts at once, so it gets none."""
    try:
        if m["n"] == MS[0]["n"] or open(W + r"\prewarm.txt", encoding="utf-8").read().strip().lower().startswith("off"):
            return
    except OSError:
        pass
    try:
        stg = per_match(a.stage, len(MS)).get(m["n"])
        ev = ((ev_of(m) + " \u00b7 " + stg) if ev_of(m) else stg) if stg else (ev_of(m) or "")
        args = [PY, W + r"\prewarm.py", folder, "--since", f"{T_START:.0f}"] + (["--event", ev] if ev else [])
        t2 = per_match(a.team2, len(MS)).get(m["n"])
        if t2:
            args += ["--team2", t2]
        if a.age:
            args += ["--age", a.age]                    # run-match gets the same --age
        OFFSETS_READY.wait(15 * 60)                     # setup writes the camera-start offset before camera-time
        if m.get("offset") is not None:
            args += ["--offset", ot.fmt(m["offset"])]
        subprocess.Popen(args, cwd=W, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=0x00000008 | NOWIN | 0x00004000)     # detached, no window, below-normal priority
        tlog(f"match {m['n']}: head start started (prewarm.py)")
    except Exception as e:
        tlog(f"match {m['n']}: head start not started ({e!r:.150})")


def copy_wait(m):
    """pipelined copy: wait for this match's clips (the copier runs one match at a time)"""
    c = COPY[m["n"]]
    if not c["ev"].is_set():
        st(f"match {m['n']}: waiting for its clips to finish copying …")
    c["ev"].wait()
    log = c["log"] or []
    tlog(f"--- match {m['n']} copy ---\n" + "\n".join(log))
    if not log or "COPY OK" not in log[-1]:
        tstop(f"card copy, match {m['n']} ({m['team2']}): " + (log[-1][9:] if log else "no log"))
    m["folder"] = log[-1].split(" \u2014 ")[-1].strip()
    st(f"copy ok: {m['folder']}")
    save()


def resume_fill(m):
    """2026-11-22 (FIXES-TODO #19, Nov 21 match 1): --resume used to keep a match whose finish had crashed, with no
    thumbnail. Check every kit item and make what's missing. False = no review sheet (the finish never completed):
    the caller rebuilds that match."""
    if not os.path.exists(m["sheet"]) or os.path.exists(os.path.join(m["folder"], "_workflow", "clips-changed.txt")):
        return False
    env = dict(UTF8, PYTHONUTF8="1", PREP_INFO=os.path.join(m["folder"], "_workflow", "youtube-info.json"),
               PREP_CAND=T + rf"\m{m['n']}\thumb-candidates")
    made = []
    if not os.path.exists(m["text"]):
        subprocess.run([PY, W + r"\prep-upload.py", "text"], cwd=W, env=env, capture_output=True, timeout=120, creationflags=NOWIN)
        made.append("YouTube text" if os.path.exists(m["text"]) else "YouTube text FAILED")
    if not os.path.exists(m["thumbnail"]):
        if not glob.glob(env["PREP_CAND"] + r"\cand-*.jpg"):
            subprocess.run([PY, W + r"\prep-upload.py", "candidates"], cwd=W, env=env, capture_output=True, timeout=900, creationflags=NOWIN)
        subprocess.run([PY, W + r"\prep-upload.py", "thumbnail", "auto"], cwd=W, env=env, capture_output=True, timeout=300, creationflags=NOWIN)
        made.append("thumbnail" if os.path.exists(m["thumbnail"]) else "thumbnail FAILED")
        cs = env["PREP_CAND"] + r"\contact.jpg"
        if os.path.exists(cs) and not os.path.exists(T + rf"\m{m['n']}\contact-small.jpg"):
            try:
                from PIL import Image
                im = Image.open(cs).convert("RGB"); w = min(im.width, 1400)
                im.resize((w, round(im.height * w / im.width))).save(T + rf"\m{m['n']}\contact-small.jpg", quality=80)
            except Exception:
                pass
    if not os.path.exists(os.path.join(m["folder"], "sync-check.txt")):
        subprocess.Popen([PY, W + r"\sync-check.py", m["folder"]], cwd=W, env=UTF8, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=NOWIN)
        made.append("sync check (running)")
    if made:
        st(f"match {m['n']}: resume made the missing " + ", ".join(made))
        for x in made:
            if "FAILED" in x:
                m.setdefault("flags", []).append(f"resume: {x} - make it by hand before the approval")
    return True


def zoom_preview(m):
    """2026-12-08 (the owner films at 1x): framing preview per match before its setup -> 'ZOOM CHECK READY match n'"""
    try:
        import auto_zoom as _az
        if not _az.enabled(m["folder"]) or os.path.exists(os.path.join(m["folder"], "_workflow", "zoom-choice.json")):
            return
        if os.path.exists(os.path.join(m["folder"], "_workflow", "zoom-proposal.json")) and \
                os.path.exists(os.path.join(_az.OUTD, f"zoom-check-{m['n']}.jpg")):
            return
        _az.preview(m["folder"], m["n"], st, m.get("team2", ""))
    except Exception as e:
        st(f"match {m['n']}: *** framing preview failed ({e!r:.120}) - the safe framing will be used")


def prepare_one(a, m, rebuild=False):
    zoom_preview(m)
    args = [PY, W + r"\run-match.py", "--folder", m["folder"], "--hold-export", "--no-picture-check", "--no-event-lookup"] + (["--rebuild"] if rebuild else [])
    if m.get("event_full") or ev_of(m):
        args += ["--event", m.get("event_full") or ev_of(m)]
    if a.age:                                     # 2026-11-02: "15U" in YouTube titles only
        args += ["--age", a.age]
    if (a.two_sets or "").strip().lower() == "all" or m["n"] in [int(x) for x in re.findall(r"\d+", a.two_sets or "")]:
        args += ["--two-sets"]
    if (a.other_scorer or "").strip().lower() == "all" or m["n"] in [int(x) for x in re.findall(r"\d+", a.other_scorer or "")]:
        args += ["--other-scorer"]
    wn = per_match(a.winner, len(MS)).get(m["n"])
    if wn:
        if wn not in ("1", "2"):
            tstop(f"--winner: match {m['n']} needs 1 or 2, not '{wn}'")
        args += ["--winner", wn]
    if m.get("offset") is not None:
        args += ["--offset", ot.fmt(m["offset"])]
    if a.test:
        args += ["--project", f"zz tournament {m['n']}", "--export-name", f"zz tournament {m['n']}"]
    st(f"match {m['n']} of {len(MS)}: setup + finish ({m['hhmm']} vs {m['team2']}) …")
    t0 = time.time()
    try:
        before_status = open(W + r"\run-match-status.txt", encoding="utf-8", errors="replace").read()
    except OSError:
        before_status = None
    subprocess.run(args, cwd=W, env=UTF8, creationflags=NOWIN)
    lines = open(W + r"\run-match-status.txt", encoding="utf-8").read().strip().splitlines()
    tlog(f"--- match {m['n']} run-match-status ---\n" + "\n".join(lines))
    # 2026-12-05 (Riverside Rapids): a setup that crashed after creating the project left it half-built; every restart then
    # stopped on "a project called ... already exists". Rebuild once as a new project version (the old one is kept).
    if not rebuild and lines and "RUN READY FOR PICTURE CHECK" not in lines[-1] \
            and "\n".join(lines) != (before_status or "").strip() and os.path.getmtime(W + r"\run-match-status.txt") >= t0 \
            and any(re.search(r"setup: ERROR: a project called '.*' already exists", l) for l in lines[-6:]):
        st(f"match {m['n']}: a half-built project from an earlier crash is in the way - rebuilt as a new project version")
        return prepare_one(a, m, rebuild=True)
    if not lines or "RUN READY FOR PICTURE CHECK" not in lines[-1]:
        tstop(f"match {m['n']} ({m['team2']}): " + (lines[-1][9:] if lines else "run-match gave no status")
              + f" — rerun: run-tournament.py --folders … --resume")
    try:
        summ = open(W + r"\run-summary.txt", encoding="utf-8").read().splitlines()
        m["flags"] = [l.split("FLAG: ", 1)[1] for l in summ if l.startswith("FLAG: ")] + \
                     [l for l in summ if "***" in l and "Scroll up" not in l]
    except Exception:
        pass
    collect_kit(m)
    # thumbnail choices of THIS match (the next setup clears the shared folder) -> for a re-pick later
    cand = OC + r"\thumb-candidates"
    dst = T + rf"\m{m['n']}\thumb-candidates"
    if os.path.isdir(cand):
        shutil.copytree(cand, dst, dirs_exist_ok=True)
        cs = OC + r"\approval-small\contact-small.jpg"
        if os.path.exists(cs):
            shutil.copy2(cs, T + rf"\m{m['n']}\contact-small.jpg")
    m["prep_min"] = round((time.time() - t0) / 60, 1)
    st(f"match {m['n']} ready ({m['prep_min']} min): {m['project']}")
    save()


def approval_kit():
    from PIL import Image, ImageDraw
    mpc = mod("mpc", "make-picture-check.py")
    appr = T + r"\approval"
    os.makedirs(appr, exist_ok=True)
    SW, TWID, PAD, HB = 1200, 600, 20, 64
    rows = []
    for m in MS:
        sh = Image.open(m["sheet_small"]).convert("RGB") if m.get("sheet_small") else Image.new("RGB", (SW, 400), "gray")
        sh = sh.resize((SW, round(sh.height * SW / sh.width)), Image.LANCZOS)
        th = Image.open(m["thumbnail"]).convert("RGB") if os.path.exists(m["thumbnail"]) else Image.new("RGB", (1280, 720), "gray")
        th = th.resize((TWID, round(th.height * TWID / th.width)), Image.LANCZOS)
        rows.append((m, sh, th))
    W2 = SW + TWID + 3 * PAD
    H2 = sum(HB + max(sh.height, th.height) + PAD for _, sh, th in rows)
    img = Image.new("RGB", (W2, H2), (2, 3, 3))
    d = ImageDraw.Draw(img)
    y = 0
    for m, sh, th in rows:
        d.rectangle([0, y, W2, y + HB - 6], fill=(30, 30, 30))
        fl = f"   ·   {len(m.get('flags', []))} flag(s)" if m.get("flags") else ""
        d.text((PAD, y + 14), f"MATCH {m['n']}   {m.get('hhmm', '')}  vs {m['team2']}{fl}",
               fill=(112, 213, 73), font=mpc.font(32))
        img.paste(sh, (PAD, y + HB))
        img.paste(th, (SW + 2 * PAD, y + HB))
        y += HB + max(sh.height, th.height) + PAD
    comb = appr + r"\tournament review sheet.jpg"
    img.save(comb, quality=85)
    kit = [comb]
    # 2026-11-09 (review finding 14): ONE small sheet for Claude to read (every match's small review sheet side by
    # side, no thumbnails) - the per-match sheets below go to the owner unread. Same detail per match as a single match.
    try:
        smalls = [(m, Image.open(m["sheet_small"]).convert("RGB")) for m in MS if m.get("sheet_small") and os.path.exists(m["sheet_small"])]
        if smalls:
            cw, gap, hh = 588, 12, 56
            smalls = [(m, s.resize((cw, round(s.height * cw / s.width)), Image.LANCZOS)) for m, s in smalls]
            ch = hh + max(s.height for _, s in smalls)
            cimg = Image.new("RGB", (len(smalls) * (cw + gap) - gap, ch), (2, 3, 3))
            cd = ImageDraw.Draw(cimg)
            for i, (m, s) in enumerate(smalls):
                x = i * (cw + gap)
                cd.text((x + 8, 10), f"M{m['n']} vs {m['team2']}"[:30], fill=(112, 213, 73), font=mpc.font(30))
                cimg.paste(s, (x, hh))
            if cimg.height > 7900:
                cimg = cimg.resize((round(cimg.width * 7900 / cimg.height), 7900), Image.LANCZOS)
            R["claude_sheet"] = appr + r"\claude sheet - all matches.jpg"
            cimg.save(R["claude_sheet"], quality=85)
    except Exception as e:
        R["claude_sheet_error"] = repr(e)[:200]
    # 2026-10-26: the combined sheet is ~6,700 px per match and chat images max out at 8000 px,
    # so each match's part is also saved on its own ("review sheet - match <n>.jpg")
    y = 0
    for m, sh, th in rows:
        h_ = HB + max(sh.height, th.height) + PAD
        part = appr + rf"\review sheet - match {m['n']}.jpg"
        piece = img.crop((0, y, W2, y + h_))
        if piece.height > 7900:
            piece = piece.resize((round(piece.width * 7900 / piece.height), 7900), Image.LANCZOS)
        piece.save(part, quality=85)
        kit.append(part)
        y += h_
    for m in MS:
        for k in ("thumbnail", "text"):
            if m.get(k) and os.path.exists(m[k]):      # 2026-11-22 (#18): "match N - ..." (same opponent twice overwrote)
                dst = appr + "\\" + f"match {m['n']} - " + os.path.basename(m[k])
                shutil.copy2(m[k], dst)
                kit.append(dst)
            elif k == "thumbnail":
                m.setdefault("flags", []).append("no thumbnail was made for this match - make one before the approval")
    R["kit"] = kit
    save()
    write_summary()
    st("APPROVAL KIT READY: " + comb)


# ---------------------------------------------------------------- exports, one after another
def project_etas(t, spf):
    """finish times for the exports still to come: one after another, from the (measured) speed"""
    for m in MS:
        if m.get("export_state") in ("EXPORT OK", "already there", "FAILED"):
            continue
        if m.get("export_state") == "rendering":
            t = max(t, m.get("eta_end", t))
            continue
        t += 60                                           # switch project + picture tweak
        t += m["frames"] * 0.0028                          # 2026-11-09: scoreboard pictures first (Nov 8: 15 min for 324,872 frames)
        end = t + m["frames"] * spf
        eta = end + 120 + (180 if m["parts"] else 0)      # same margins as export_status
        m.update({"eta": hm(eta), "eta_iso": iso(eta), "eta_how": "estimate", "eta_end": end})
        t = end



# ---------------------------------------------------------------- uploads after the owner's OK (2026-10-26)
# Claude writes upload-approved.txt ("all" or "1,3") when the owner OKs the approval kit; each match is then
# uploaded (Unlisted, Home Team channel + season playlist) as soon as its export is OK, one at a time,
# while the next match exports. Status lines: "match <n> UPLOAD OK <url>" / "match <n> UPLOAD FAILED".
UP_APPROVED = W + r"\upload-approved.txt"
UP_STATUS = W + r"\yt-upload-status.txt"
PLAYLIST = "Home Team 14U \u2013 2026-2027 Season"
PLAYLIST_ID = "YOUR_PLAYLIST_ID"                     # 2026-11-09 (review finding 17): by id, checked on the channel that day
UPQ, UPCUR = [], {}
T_HOLD = [T_START]                                   # 2026-12-05: when upload-hold.txt starts to count (see hold_since)
UP_TRIES = 3                                         # 2026-12-05: a failed upload is retried, then holds the later matches


_APPROVAL_SAID = {}


def approved_set():
    """2026-11-19 fix (Polar sat 11 min after his OK because 'all sync-ok' matched no match):
    'all' / 'ok' / 'yes' ANYWHERE in the text (e.g. 'all sync-ok', 'ok to all') = every match;
    otherwise the match numbers in it ('1,3', '1,3 sync-ok'). Every new approval text is echoed in the
    status as 'upload approval read: ...', and a fresh file that approves NO match is reported loudly."""
    if not fresh(UP_APPROVED):
        return None
    raw = open(UP_APPROVED, encoding="utf-8").read().strip()
    txt = raw.lower()
    import auto_upload as _au                      # 2026-11-22 audit B1: same rules as run-match
    got = _au.approved(raw, {m["n"] for m in MS})
    key = (raw, os.path.getmtime(UP_APPROVED))
    if _APPROVAL_SAID.get("k") != key:
        _APPROVAL_SAID["k"] = key
        if got:
            st(f"upload approval read: '{raw}' -> match(es) {','.join(str(n) for n in sorted(got))}"
               + (" (sync-ok)" if "sync-ok" in txt else ""))
        else:
            st(f"*** UPLOAD APPROVAL NOT UNDERSTOOD: upload-approved.txt says '{raw}' - approves no match; "
               "write 'all', 'all sync-ok', '1,3' or '1,3 sync-ok'")
    return got


def sync_gate(m, force=False):
    """the score-timing check before an automatic upload - shared code in auto_upload.py (2026-11-22 audit B1)"""
    import auto_upload as _au
    return _au.sync_gate(m.get("folder"), force, m.setdefault("sync_wait_since", time.time()))


PUMP_LOCK = threading.RLock()


def pump_thread(a):
    """2026-11-22 (FIXES-TODO #14): uploads used to stall while the next match drew its scoreboard pictures and
    during the 1-6 min speed sleep after EXPORT STARTED (pump_uploads only ran inside the export-wait loop).
    This thread pumps every 20 s for the whole export stage."""
    def loop():
        while not PUMP_STOP.is_set():
            try:
                pump_uploads(a)
            except Exception as e:
                tlog("upload pump error: " + repr(e)[:300])
            PUMP_STOP.wait(20)
    threading.Thread(target=loop, name="upload-pump", daemon=True).start()


PUMP_STOP = threading.Event()


def pump_uploads(a):
    with PUMP_LOCK:
        return _pump_uploads(a)


def _pump_uploads(a):
    """start / finish queued uploads; returns True while something is still waiting or uploading"""
    if UPCUR.get("proc") is not None:
        if UPCUR["proc"].poll() is None:
            return True
        m = UPCUR["m"]
        body = open(UP_STATUS, encoding="utf-8", errors="replace").read() if os.path.exists(UP_STATUS) else ""
        # 2026-12-05 (Codex review): the status belongs to THIS attempt only if yt-upload rewrote it ("upload started:
        # <file>", first line) after the launch marker below - never take a previous upload's success lines.
        mine = bool(UPCUR.get("token")) and UPCUR["token"] not in body \
            and re.search(r"^\d\d:\d\d:\d\d upload started: " + re.escape(os.path.basename(m["export_file"])) + r" ", body) is not None
        tail = body.strip().splitlines() if mine else []
        okl = [l for l in tail if "UPLOAD OK" in l]
        if okl:
            url = okl[-1].split("UPLOAD OK ", 1)[1].split()[0]
            m["upload"] = url
            st(f"match {m['n']} UPLOAD OK {url}")
            extra = [l for l in tail if "NOT set" in l or "NOT found" in l]
            for l in extra:
                st(f"match {m['n']} upload note: {l[9:]}")
        else:
            m["up_tries"] = m.get("up_tries", 0) + 1
            why = tail[-1][9:] if tail else "no status"
            # 2026-12-05 (Codex review): the video may be on YouTube although a later step (thumbnail / playlist /
            # check / receipt) failed - never upload it twice. This attempt's own "uploaded: <url>" line first, then
            # the receipt log; a receipt log that exists but can't be read = unknown -> look again in 2 min.
            url = next((mm.group(1) for mm in (re.search(r"uploaded: (https://\S+)", l) for l in tail) if mm), None)
            unknown = False
            if not url:
                state, url = receipt(m["export_file"])
                unknown = state == "unknown"
            if url:
                m["upload"] = url
                st(f"match {m['n']} UPLOAD OK {url} - but a later step failed ({why}); fix by hand with yt-upload.py update")
            elif unknown:
                m["up_tries"] -= 1
                m["retry_at"] = time.time() + 120
                UPQ.insert(0, m)
                st(f"match {m['n']} upload failed ({why}) and the upload log can't be read - looking again in 2 min, no re-upload yet")
            elif m["up_tries"] < UP_TRIES:                 # 2026-12-05 (Codex review): retry, and keep the order -
                m["retry_at"] = time.time() + 120        # a failed match used to drop out and let the next one go first
                UPQ.insert(0, m)
                st(f"match {m['n']} upload failed ({why}) - retry {m['up_tries']} of {UP_TRIES - 1} in 2 min")
            else:
                m["upload"] = "FAILED"
                UPQ.insert(0, m)
                st(f"match {m['n']} UPLOAD FAILED {UP_TRIES} times: {why} - the matches after it wait (uploads go in match order)")
        UPCUR.clear(); save(); write_summary()
    ok = approved_set()
    ok = set(ok) if ok is not None else set()
    try:                                             # 2026-12-05: "hold" beats every approval, the one-shot
        import auto_upload as _au                    # standing OK included (upload-hold.txt was ignored for approved matches)
        for m in UPQ:
            if m["n"] in ok and _au.held(T_HOLD[0], m["n"]):
                ok.discard(m["n"])
                if m.get("auto_said") != "hold":
                    m["auto_said"] = "hold"
                    st(f"match {m['n']}: upload on hold (the owner said hold) - goes when upload-hold.txt no longer names it")
    except Exception as e:                           # can't tell whether the owner said hold -> nothing uploads this round
        tlog("hold check error: " + repr(e)[:200])
        ok = set()
    try:                                             # 2026-11-22: auto-upload when nothing is flagged
        import auto_upload as _au
        if _au.enabled():
            for m in UPQ:
                if m["n"] in ok:
                    continue
                if _au.held(T_HOLD[0], m["n"]):
                    if m.get("auto_said") != "hold":
                        m["auto_said"] = "hold"; st(f"match {m['n']}: auto-upload not used (the owner said hold) - waits for his OK")
                    continue
                c_, why_ = _au.clean(m.get("folder"), m.get("flags"))
                if c_ == "ok":
                    ok.add(m["n"]); m["auto_upload"] = True
                    if m.get("auto_said") != "ok":
                        m["auto_said"] = "ok"; st(f"match {m['n']}: auto-upload - nothing flagged, score timing OK - no OK needed")
                elif c_ == "no" and m.get("auto_said") != why_:
                    m["auto_said"] = why_; st(f"match {m['n']}: auto-upload not used ({why_}) - waits for the owner's OK")
    except Exception as e:
        tlog("auto-upload check error: " + repr(e)[:200])
    if not ok:
        return bool(UPQ)
    UPQ.sort(key=lambda x: x["n"])                   # 2026-12-05: never upload out of order - the first match
    for m in list(UPQ):                              # still waiting (OK, hold or score-timing check) holds the ones after it
        before = [x for x in MS if x["n"] < m["n"] and not up_done(x)]
        if before:                                   # an earlier match not uploaded yet (not even queued) holds this one
            if m.get("order_said") != f"before {before[0]['n']}":
                m["order_said"] = f"before {before[0]['n']}"
                st(f"match {m['n']} waits for match {before[0]['n']} to upload first (uploads go in match order)")
            break
        if m.get("upload") == "FAILED" or time.time() < m.get("retry_at", 0):
            break
        if m["n"] not in ok:
            if m.get("order_said") != "wait":
                m["order_said"] = "wait"
                later = [x["n"] for x in UPQ if x["n"] > m["n"]]
                if later:
                    st(f"match(es) {','.join(map(str, later))} wait for match {m['n']} (uploads go in match order)")
            break
        if a.test:
            UPQ.remove(m)
            st(f"match {m['n']} upload skipped (test run)"); m["upload"] = "test - not uploaded"
            continue
        g = sync_gate(m, force=fresh(UP_APPROVED) and m["n"] in (approved_set() or set())
                      and "sync-ok" in open(UP_APPROVED, encoding="utf-8").read().lower())
        if g != "ok":
            if g != "wait" and not m.get("held_said"):
                m["upload"] = "HELD"; m["held_said"] = True
                st(f"match {m['n']} UPLOAD HELD - {g[6:]} - needs the owner's OK (upload-approved.txt '{m['n']} sync-ok')")
                save(); write_summary()
            break                                      # stays queued, first in line: waits for the check / the owner's sync-ok,
                                                       # and the matches after it wait too (2026-12-05: in order)
        state, url = receipt(m["export_file"])        # 2026-12-05 (Codex review): never upload a video that is already up
        if state == "found":
            UPQ.remove(m); m["upload"] = url
            st(f"match {m['n']}: already on YouTube - {url} (not uploaded again)")
            save(); write_summary()
            continue
        if state == "unknown":
            if m.get("receipt_said") != "unknown":
                m["receipt_said"] = "unknown"
                st(f"match {m['n']}: the upload log can't be read - waiting (it may already be on YouTube)")
            break
        args = [PY, W + r"\yt-upload.py", "upload", "--channel", "main", "--expect-channel", "Home Team",
                "--video", m["export_file"],
                "--text", m["text"], "--thumb", m["thumbnail"], "--playlist", PLAYLIST, "--playlist-id", PLAYLIST_ID]
        token = f"attempt {os.getpid()}-{time.time():.3f} match {m['n']}"   # 2026-12-05: marks the status as not yet rewritten
        with open(UP_STATUS, "w", encoding="utf-8") as f_:
            f_.write(time.strftime("%H:%M:%S ") + f"upload queued ({token})\n")
        UPCUR.update({"m": m, "proc": subprocess.Popen(args, cwd=W, env=UTF8, creationflags=NOWIN), "token": token})
        UPQ.remove(m)                                # 2026-12-05 (Codex review): only once the uploader really started
        st(f"match {m['n']} uploading \u2026")
        return True
    return bool(UPQ)

def export_all(a, picks):
    rm = mod("run_match", "run-match.py")
    rm.STATUS = TSTATUS
    rm.RESULT = W + r"\tournament-phases.json"

    def _stop(reason):
        raise Stop(reason)
    rm.stop = _stop
    rm.RECOVER_MAX = 0                                    # 2026-11-22: crash recovery is for setup/finish (run-match children)
    try:
        r = rm.connect()
    except Stop as e:
        tstop(str(e))
    pm = r.GetProjectManager()
    ns = argparse.Namespace(event=None, tavo=False, project=None, export_name=None,
                            live_scoreboard=getattr(a, "live_scoreboard", False))
    spf = 0.95 / 59.94                                    # until measured (prepare-match's estimate)
    pump_thread(a)                                        # 2026-11-22 (#14)
    ready_said = bool(R.get("ready_said"))               # 2026-11-09: already said after the approval kit
    project_etas(time.time(), spf)
    write_summary()
    for m in MS:
        from export_validation import validate_export, next_export_name
        exists = os.path.exists(m["export_file"])
        valid, reason = validate_export(m["export_file"], m["frames"]) if exists else (False, "missing")
        if exists and not valid:
            m["export_name"] = next_export_name(m["export_file"])
            st(f"match {m['n']}: existing export failed verification ({reason}); kept intact, retry as {m['export_name']}")
        if valid:
            m["export_state"] = "already there"
            st(f"match {m['n']}: export already there — not redone: {m['export_file']}")
            state, url = receipt(m["export_file"])       # 2026-11-22 (one-shot #28) / 2026-12-05 (Codex review): every
            if state == "found":                          # resume finishes what the stop left undone, in match order
                                                          # ("unknown" is queued: the launch re-checks and waits)
                m["upload"] = url
                st(f"match {m['n']}: already uploaded before the restart - {url}")
            else:
                with PUMP_LOCK:
                    UPQ.append(m)
                pump_uploads(a)
            continue
        try:
            cur = pm.GetCurrentProject()
            if cur and cur.IsRenderingInProgress():
                raise Stop(f"'{cur.GetName()}' is still exporting")
            if not cur or cur.GetName() != m["project"]:
                # 2026-11-22 (one-shot test): a freshly started Resolve sits on "Untitled Project" - SaveProject on it
                # opens a "Save current project" name box that blocks the run (seen after the export-crash restart)
                if cur and not cur.GetName().lower().startswith("untitled project"):
                    cur.DeleteAllRenderJobs()
                    pm.SaveProject()
                if not pm.LoadProject(m["project"]):
                    raise Stop(f"couldn't open project '{m['project']}'")
            r.OpenPage("edit")
            pick = picks[m["n"] - 1]
            ch = rm.parse_choice(pick) if pick else \
                ("option 1: as filmed (no answer for this match)",) + rm.PIC_OPTIONS[1][1:] + ("top",)
            rm.save_picture_choice(m["folder"], ch)      # 2026-12-06: TAVO uses the same zoom + brightness
            m["picture"] = rm.apply_picture(r, ch, folder=m["folder"], n=m["n"], since=T_START,
                                            say=lambda s_, n_=m["n"]: st(f"match {n_} " + s_))   # 2026-12-08: + auto framing
            st(f"match {m['n']} picture: {m['picture']}")
            ns.export_name = m.get("export_name") or (f"zz tournament {m['n']}" if a.test else None)
            res = rm.export_waiting(r, ns, m["folder"], lambda s_: st(f"match {m['n']} " + s_))
            st(f"match {m['n']} export: " + rm.last(res))
            if not res.get("ok"):
                raise Stop(f"match {m['n']} export didn't start — " + rm.last(res)[:200])
            t0 = time.time()
            m.update({"export_state": "rendering", "export_file": res.get("file"), "frames": res.get("frames", m["frames"]),
                      "eta": res.get("eta"), "eta_iso": res.get("eta_iso"), "eta_how": "estimate",
                      "eta_end": t0 + m["frames"] * spf})
            project_etas(time.time(), spf)
            write_summary()
            # measure the real speed (~15 % in, 1-6 min), then wait for the end
            mins = m["frames"] / m["fps"] / 60
            cap = 120 if res.get("scoreboard") == "pictures" else 360    # 2026-10-19: steady speed now
            time.sleep(max(60, min(cap, mins * 60 * 0.15)))
            measured = False
            while True:
                s = rm.phase(r, "export_status", ns, m["folder"])
                if s.get("done") or not s.get("rendering"):
                    break
                pct = s.get("percent")
                # 2026-10-09: keep re-measuring — a render can slow down part-way (test: 6 % said 19:08,
                # it ended ~20:00), and the upload reminders go by these times
                if measured and pct and s.get("eta_iso") and not s.get("joining"):
                    old_eta = m.get("eta_said") or m.get("eta_iso")
                    spf = (time.time() - t0) * 100 / pct / m["frames"]
                    m.update({"eta": s.get("eta"), "eta_iso": s.get("eta_iso"), "eta_how": f"measured at {pct}%",
                              "eta_end": t0 + m["frames"] * spf})
                    project_etas(time.time(), spf)
                    write_summary()
                    if old_eta and abs(time.mktime(time.strptime(old_eta[:19], "%Y-%m-%dT%H:%M:%S")) -
                                       time.mktime(time.strptime(m["eta_iso"][:19], "%Y-%m-%dT%H:%M:%S"))) > 600:
                        st(f"match {m['n']}: finish time now ~{m['eta']} ({m['eta_iso']}, {pct}%)")
                        m["eta_said"] = m["eta_iso"]
                if not measured and pct and pct >= 3 and not s.get("joining"):
                    spf = (time.time() - t0) * 100 / pct / m["frames"]
                    measured = True
                    m.update({"eta": s.get("eta"), "eta_iso": s.get("eta_iso"), "eta_how": f"measured at {pct}%"})
                    m["eta_end"] = t0 + m["frames"] * spf
                    project_etas(time.time(), spf)
                    write_summary()
                    if not ready_said:
                        ready_said = True
                        st(f"{ready_word()} — exporting match {m['n']} of {len(MS)}, "
                           f"done ~{m['eta']} ({m['eta_iso']}); all exports done ~{MS[-1].get('eta')}")
                pump_uploads(a)
                time.sleep(60 if not s.get("joining") else 30)
            ok = bool(s.get("ok"))
            m["export_state"] = "EXPORT OK" if ok else "FAILED"
            m["export_check"] = rm.last(s)
            m.update({"eta": hm(time.time()), "eta_iso": iso(time.time()), "eta_how": "finished"})
            if not ready_said:                             # very short export: done before measuring
                ready_said = True
                st(f"{ready_word()} — match {m['n']} already exported")
            project_etas(time.time(), spf)
            save()
            write_summary()
            st(f"match {m['n']} " + (f"EXPORT OK: {m['export_file']}" if ok else "*** EXPORT CHECK FAILED: " + rm.last(s)))
            if ok:
                with PUMP_LOCK:
                    UPQ.append(m)
                pump_uploads(a)
            if not ok:
                raise Stop(f"match {m['n']} export check failed — " + rm.last(s)[:200])
        except Stop as e:
            m["export_state"] = m.get("export_state") if m.get("export_state") == "EXPORT OK" else "FAILED"
            tstop(str(e))
        except Exception:
            R["crash"] = traceback.format_exc()[-1500:]
            tstop(f"match {m['n']} export crashed — see tournament-result.json")


def tavo_all():
    for m in MS:
        if m["n"] not in (R.get("tavo_list") or []):
            continue
        st(f"match {m['n']} TAVO file …")
        env = dict(UTF8, TAVO_INFO=os.path.join(m["folder"], "_workflow", "youtube-info.json"))
        stg = per_match((R.get("args") or {}).get("stage"), len(MS)).get(m["n"])   # 2026-11-22 (#20): stage in the TAVO name
        if stg:
            env["TAVO_STAGE"] = stg
        if "brighter" in str(m.get("picture", "")).lower():      # 2026-10-26: same look as YouTube, never the zoom
            env["TAVO_BRIGHT"] = "1"
        subprocess.run([PY, W + r"\make-tavo.py"], cwd=W, env=env, creationflags=NOWIN)
        tv = open(W + r"\tavo-log.txt", encoding="utf-8").read().strip().splitlines()
        m["tavo_state"] = tv[-1][9:] if tv else "no log"
        tlog(f"--- match {m['n']} TAVO ---\n" + "\n".join(tv[-6:]))
        st(f"match {m['n']} TAVO: {m['tavo_state']}")
        save()
        write_summary()


# ---------------------------------------------------------------- thumbnail re-pick
def repick(n, cand):
    R2 = json.load(open(TRESULT, encoding="utf-8"))
    m = [x for x in R2["matches"] if x["n"] == int(n)][0]
    env = dict(UTF8, PREP_INFO=os.path.join(m["folder"], "_workflow", "youtube-info.json"),
               PREP_CAND=T + rf"\m{m['n']}\thumb-candidates")
    if (m.get("project") or "").lower().startswith("zz"):
        env["PREP_OUT"] = OC + r"\zz-test-out"
    r = subprocess.run([PY, W + r"\prep-upload.py", "thumbnail", str(cand)], cwd=W, env=env,
                       capture_output=True, text=True, creationflags=NOWIN)
    print(r.stdout + r.stderr)
    th = [l for l in r.stdout.splitlines() if l.startswith("THUMBNAIL: ")]
    if th:                                          # 2026-11-22 (#18): same "match N - ..." name as the kit
        dst = T + r"\approval" + "\\" + f"match {m['n']} - " + os.path.basename(m["thumbnail"])
        shutil.copy2(m["thumbnail"], dst)
        print("KIT COPY: " + dst)


# ---------------------------------------------------------------- main
def main():
    if len(sys.argv) > 1 and sys.argv[1] == "thumbnail":
        return repick(sys.argv[2], sys.argv[3])
    ap = argparse.ArgumentParser()
    ap.add_argument("--date"); ap.add_argument("--folders", nargs="+")
    ap.add_argument("--team", default="Home Team")   # 2026-11-09: only this team's match files (Drive folder is shared)
    ap.add_argument("--event"); ap.add_argument("--ask-event", action="store_true")
    ap.add_argument("--no-event-lookup", action="store_true")   # 2026-11-24: don't take the event from the web app
    ap.add_argument("--tavo", nargs="?", const="all")
    ap.add_argument("--resume", action="store_true"); ap.add_argument("--test", action="store_true")
    ap.add_argument("--dry-run", action="store_true"); ap.add_argument("--no-picture-check", action="store_true")   # kept: no-op since 2026-11-22
    ap.add_argument("--live-scoreboard", action="store_true")   # 2026-10-19: skip the scoreboard pictures
    ap.add_argument("--offset")                  # camera started N s before START: "5" or "1:5,3:2"
    ap.add_argument("--team2")                   # 2026-10-26: per-match opponent names "2:Oakridge Lions 15U,3:Eastview Apex 15U"
    ap.add_argument("--stage")                   # 2026-10-26: per-match stage "1-4:Pool Play,5:Play Off" -> event.txt "<event> \u00b7 <stage>"
    ap.add_argument("--age")                     # 2026-11-02: "15U" -> added after the opponent in YouTube titles/descriptions only
    ap.add_argument("--two-sets")                # 2026-11-02: "3" / "1,3" / "all": scorekeeper set to best of 3 by mistake -> 2 sets total
    ap.add_argument("--other-scorer")            # 2026-11-22 (#13): "all" / "2,3" = someone else scored those matches on their phone
    ap.add_argument("--one-shot", action="store_true")   # 2026-11-22 (#25): no approval / questions; waits + restarts itself
    ap.add_argument("--restart-n", type=int, default=0)  # one-shot restarts so far (set by the run itself)
    ap.add_argument("--winner")                  # 2026-11-22 (#8): "3:1" = match 3: count team 1 (us) the winners, its last set (time ran out) not counted
    ap.add_argument("--no-zoom", action="store_true")    # 2026-12-08: filmed at 2x - no auto framing
    a = ap.parse_args()
    if a.no_zoom:
        os.environ["AUTO_ZOOM"] = "off"
    ONE.update(on=a.one_shot, args=a)
    T_HOLD[0] = hold_since(a)
    st("TOURNAMENT STARTED " + " ".join(sys.argv[1:]), first=True)
    open(TLOG, "w", encoding="utf-8").write("run-tournament " + time.strftime("%Y-%m-%d %H:%M") + "\n")
    try:                                                  # 2026-11-22 (#16): everything missing, in one go
        import preflight as _pf
        if a.one_shot:                                    # 2026-11-22 (#27): wait for the card / Drive, start Resolve
            try:
                import alert as _al0
                _alf = lambda t_, b_: _al0.alert(t_, b_, key="wait " + b_[:60])
            except Exception:
                _alf = None
            _mi, _wa, _ln = _pf.wait_ready(st, True, not a.folders, alert=_alf, ingest=True)
        else:
            _mi, _wa, _ln = _pf.check(tournament=True, need_card=not a.folders, ingest=True, say=st)
            if any("not open" in x for x in _mi):        # 2026-11-22: Claude may start Resolve itself
                _pf.start_resolve(st)
                _mi, _wa, _ln = _pf.check(tournament=True, need_card=not a.folders)
        st(_ln)
        R["preflight"] = _ln
        if _mi:
            tstop("pre-flight: " + "; ".join(_mi))
    except SystemExit:
        raise
    except Exception as e:
        st(f"pre-flight check failed to run ({e!r:.120}) - carrying on")
    if a.test:
        if not a.folders or not all(os.path.basename(f.rstrip("\\")).lower().startswith("zz") for f in a.folders):
            tstop("--test only on zz test folders")
        os.environ.setdefault("PREP_OUT", OC + r"\zz-test-out")   # 2026-11-22: keep zz-test.py's own folder (kit looked in the wrong place)
        os.makedirs(os.environ["PREP_OUT"], exist_ok=True)
    if os.path.isdir(T):                                  # this run's own working copies only
        for x in glob.glob(T + r"\*"):                   # --resume keeps each match's m<n>\ (thumbnail choices)
            if not (a.resume and os.path.basename(x).startswith("m") and os.path.isdir(x)):
                shutil.rmtree(x, ignore_errors=True) if os.path.isdir(x) else os.remove(x)
    os.makedirs(T, exist_ok=True)
    R["args"] = vars(a)
    R["event"] = a.event
    if a.one_shot:                                        # 2026-11-22 (#25): the owner's standing OK - every match, sync flags don't hold
        open(UP_APPROVED, "w", encoding="utf-8").write("all sync-ok (one-shot)\n")
        if a.ask_event and not a.event:
            st("one-shot: no event given - taken from the web app if one was added, else none (never asked mid-run)")
            a.ask_event = False

    # 0. matches + space
    matches_from_folders(a) if a.folders else matches_from_card(a)
    R["tavo_list"] = list(range(1, len(MS) + 1)) if a.tavo == "all" else \
        [int(x) for x in re.findall(r"\d+", a.tavo or "")]
    st(f"{len(MS)} matches on {R.get('date')}: " + ", ".join(f"{m['n']}) {m['hhmm']} vs {m['team2']}" for m in MS))
    if not R.get("event") and not a.no_event_lookup:
        web_event(a)                                      # 2026-11-24: the event typed on the parents' web app
    space_check(a)
    copy_gb = 0 if a.folders else sum(m.get("gb", 0) for m in MS)
    approx = time.time() + copy_gb * COPY_S_PER_GB + len(MS) * 6 * 60 + 60
    st(f"plan: copy {copy_gb:.0f} GB (~{copy_gb * COPY_S_PER_GB / 60:.0f} min), set up {len(MS)} matches "
       f"(~6 min each) — approval kit ~{hm(approx)} ({iso(approx)})")
    save()

    announce_offsets(a)                                   # 2026-10-14: goes out with the picture check

    # 1. (2026-11-22 audit A3: the tournament picture check was removed - the run sheet always passed
    #    --no-picture-check and no picture answer has been given since 2026-10-25; every match exports as filmed)
    if a.dry_run:
        write_summary()
        st("TOURNAMENT DRY RUN DONE")
        return

    # 2. copy, match by match (each match's clips into its own folder)
    # 2026-10-26 perf: when the picture check doesn't need the copied files (clock-time matches, or no
    # picture check), the card copies in the background and match 1 is set up as soon as ITS clips are
    # in. Card ~85 MB/s (~5 min per match) overlaps setup + finish (~6 min per match): ~20 min saved on
    # a 5-match day. The copier only runs copy-card.py one match at a time (as before) and keeps the
    # log lines; status/log writing and stopping stay in this thread.
    pipelined = not a.folders
    if pipelined:
        COPY.update({m["n"]: {"ev": threading.Event(), "log": None} for m in MS})
        def copier():
            for m in MS:
                c = COPY[m["n"]]
                try:
                    subprocess.run([PY, W + r"\copy-card.py", "--match", m["json"]], cwd=W, env=UTF8, creationflags=NOWIN)
                    c["log"] = open(W + r"\copy-card-log.txt", encoding="utf-8").read().strip().splitlines()
                except Exception as e:
                    c["log"] = [f"         copier error {e!r}"]
                c["ev"].set()
                if c["log"] and "COPY OK" in c["log"][-1]:
                    start_prewarm(a, m, c["log"][-1].split(" \u2014 ")[-1].strip())
                if not c["log"] or "COPY OK" not in c["log"][-1]:
                    for rest in MS[MS.index(m) + 1:]:          # stop copying; the main thread reports it
                        COPY[rest["n"]]["log"] = ["         not copied (an earlier match's copy failed)"]
                        COPY[rest["n"]]["ev"].set()
                    return
        threading.Thread(target=copier, name="card-copy", daemon=True).start()
        st(f"copying the card in the background (match 1 is set up as soon as its clips are in)")
    elif not a.folders:
        for m in MS:
            st(f"copying match {m['n']} of {len(MS)} ({m.get('gb', 0):.1f} GB) …")
            subprocess.run([PY, W + r"\copy-card.py", "--match", m["json"]], cwd=W, env=UTF8, creationflags=NOWIN)
            log = open(W + r"\copy-card-log.txt", encoding="utf-8").read().strip().splitlines()
            tlog(f"--- match {m['n']} copy ---\n" + "\n".join(log))
            if not log or "COPY OK" not in log[-1]:
                tstop(f"card copy, match {m['n']} ({m['team2']}): " + (log[-1][9:] if log else "no log"))
            m["folder"] = log[-1].split(" — ")[-1].strip()
            st(f"copy ok: {m['folder']}")
            save()

    # 3. event, asked once (same as run-match --ask-event)
    if a.ask_event and not R["event"]:
        for i in range(40):
            if fresh(PENDING):
                ev = open(PENDING, encoding="utf-8").read().strip()
                R["event"] = None if ev.lower() in ("", "none", "no", "-") else ev
                break
            if i == 0:
                st("waiting for the event name (event-pending.txt) …")
            time.sleep(15)
        st("event: " + (R["event"] or "none"))

    # 3b. camera-start offsets (2026-10-14): --offset or the owner's answer; written by run-match into each folder's .json
    resolve_offsets(a)
    OFFSETS_READY.set()                                   # 2026-11-23: the head starts need each match's offset

    # 3c. per-match opponent names / stage labels (2026-10-26); pipelined copy: per match, below
    if not pipelined:
        apply_overrides(a)
        for m in MS[1:]:                                  # 2026-11-23: clips already on E: -> head start for 2..N now
            if not (a.resume and os.path.exists(os.path.join(m["folder"], "_workflow", "prepare-state.json"))):
                start_prewarm(a, m, m["folder"])

    # 4. setup + finish, match by match
    for m in MS:
        if pipelined:
            copy_wait(m)
            apply_overrides(a, [m])
        if a.test:
            m["export_name"] = f"zz tournament {m['n']}"
        if a.resume and os.path.exists(os.path.join(m["folder"], "_workflow", "prepare-state.json")):
            collect_kit(m)
            if resume_fill(m):                         # 2026-11-22 (#19): make whatever a crash left undone
                st(f"match {m['n']}: already set up ({m['project']}) — kept")
                continue
            st(f"match {m['n']}: set up but its finish never completed (no review sheet) — rebuilt as a new project version")
            prepare_one(a, m, rebuild=True)
            continue
        prepare_one(a, m)

    # 5. one approval kit
    approval_kit()
    # 2026-11-09 (review finding 11): the approval goes out as soon as the kit is ready, not after match 1's scoreboard
    # pictures + 3 % of its export; the finish times are estimates and are re-measured once exporting
    project_etas(time.time(), 0.95 / 59.94)
    write_summary()
    R["ready_said"] = True
    st(f"{ready_word()} — kit ready, exports start now; estimated done: match 1 ~{MS[0].get('eta')}, "
       f"all ~{MS[-1].get('eta')} ({MS[-1].get('eta_iso')}, estimate - re-measured while exporting)")

    # 6. every match as filmed (picture options: run-match --picture on a single match)
    picks = [None] * len(MS)

    # 7. exports, one after another; 8. TAVO afterwards
    export_all(a, picks)
    # uploads still queued: wait for them (and up to 3 h for the owner's OK if it hasn't come yet)
    t_up = time.time()
    while pump_uploads(a) and time.time() - t_up < 3 * 3600:
        if approved_set() is None and UPQ and time.time() - t_up < 5:
            st("exports done \u2014 uploads wait for the owner's OK (upload-approved.txt)")
        time.sleep(30)
    if UPQ:
        st("uploads NOT done (no OK in 3 h): " + ", ".join(str(m["n"]) for m in UPQ))
    tavo_all()
    if not a.test:
        if a.one_shot:
            import auto_upload as _au
            _au.start_archive(st, PY, W, wait=True)       # 2026-11-22 (#27): J: not in -> waits for it
        else:
            start_archive(st)                             # 2026-11-22 (#11): after the last export + TAVO
    okc = sum(1 for m in MS if m.get("export_state") in ("EXPORT OK", "already there"))
    save()
    extra = []
    if a.one_shot:                                        # 2026-11-22 (#25): one final summary - what to check later
        import auto_upload as _au
        upc, chk = 0, []
        for m in MS:
            u = m.get("upload") or ""
            if u.startswith("http") or u.startswith("test"):
                upc += 1
            else:
                chk.append(f"match {m['n']} not uploaded ({u or 'no upload'})")
            try:
                c_, why_ = _au.clean(m.get("folder"), m.get("flags"))
            except Exception as e:
                c_, why_ = "no", repr(e)[:80]
            if c_ != "ok":
                chk.append(f"match {m['n']} vs {m['team2']}: {why_[:140]}")
            ab = bright_of(m) or {}
            if "very dark" in ab.get("note", ""):
                chk.append(f"match {m['n']}: {ab['note']}")
        extra = [f"ONE-SHOT: {upc} of {len(MS)} uploaded"] + (["check later: " + " | ".join(chk)] if chk else ["nothing flagged"])
    write_summary(extra)
    st(f"TOURNAMENT EXPORTS DONE — {okc} of {len(MS)} OK" + (" (TAVO done)" if R.get("tavo_list") else "")
       + (" — " + "; ".join(extra) if extra else ""))


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        R["crash"] = traceback.format_exc()[-1500:]
        tstop("run-tournament crashed — see tournament-result.json")
