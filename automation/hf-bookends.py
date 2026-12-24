"""
Home Team - HyperFrames intro + FINAL screens (the owner approved 2026-10-04).

Not run on its own: make-bookends.py "render intro|summary" exec()s this file and
calls render(kind, p, log, logo_for). It writes the SAME files the classic
renderer wrote (<match folder>\\intro-overlay.mov / summary-overlay.mov, 4K
ProRes 4444, premultiplied alpha, exact frame count from bookends.json), so
place-bookends.py and the rest of the workflow are unchanged. Returns True when
the file is written; any problem raises, and make-bookends.py then draws the
classic intro/summary instead (automatic fallback).

Templates: hyperframes\\team-intro\\ and hyperframes\\team-final\\ (HTML + GSAP).
Each render writes that folder's match.js (the match data) and copies the
team logos into its logos\\ folder.

Render time savers:
  * Only the moving parts are rendered. The intro template is rendered with a
    0.05 s hold; the real hold (bookends.json "hold_s", 4.2 s normally) is made
    here by repeating one still frame. The FINAL is rendered for 6.9 s (all its
    motion) and its last frame is repeated to the planned length.
  * The raw renders are cached in hyperframes\\_renders\\ with the data they were
    made from; a re-run for the same match skips straight to the ~20 s assembly.
"""
import datetime, glob, hashlib, json, os, re, shutil, subprocess, time

WORK = r"C:\Users\YOURNAME\scoreboard-pipeline"
HF = os.path.join(WORK, "hyperframes")
RAW = os.path.join(HF, "_renders")
NPX = r"C:\Program Files\nodejs\npx.cmd"
HF_PKG = "hyperframes@0.8.114"        # pinned: the version the templates were approved on
WORKERS = "4"                         # per render; intro + FINAL render at the same time
FPS_NUM, FPS_DEN = 60000, 1001
FPS = FPS_NUM / FPS_DEN

# Intro timing (seconds, set in team-intro/index.html). Keep in step with make-bookends.py.
BUILD_S = 3.145                       # everything on screen ((1.4 + ENTER 0.45) x 1.7)
RAW_HOLD_S = 0.05                     # hold baked into the template (HOLD in EXIT, team-intro/index.html)
EXIT_S = 1.7                          # exit, panel gone by ~1.45 s

ENC = ["-c:v", "prores_ks", "-profile:v", "4444", "-pix_fmt", "yuva444p10le", "-alpha_bits", "16",
       "-vendor", "apl0", "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709"]
# HyperFrames writes straight alpha; Resolve is told the clips are premultiplied
# (place-bookends.py, same as the classic clips), so premultiply here.
TO_OUT = "format=gbrap16le,premultiply=inplace=1,scale=out_color_matrix=bt709:out_range=tv,format=yuva444p10le"
NOWIN = 0x08000000


# ------------------------------------------------------------------ DATA
def _season(date):
    y, m = int(date[:4]), int(date[5:7])
    a = y if m >= 8 else y - 1
    return f"{a}\u2013{(a + 1) % 100:02d}"


def _date(date):
    return datetime.date.fromisoformat(date).strftime("%a, %b %d, %Y").upper().replace(" 0", " ")


def _format(info):
    f = info.get("format") or {}
    # the scorekeeper's 4 format codes first (older match files lack "sets" or "pts")
    code = str(f.get("code") or "")
    m = re.match(r"^(bo3|2of2|scrim)(-15)?$", code)
    if m and m.group(1) == "scrim":       # 2026-10-04: practice scrimmage, sets until time's up
        return "SCRIMMAGE", f"SETS TO {15 if m.group(2) else 25}"
    if m:
        return ("BEST OF 3" if m.group(1) == "bo3" else "2 SETS"), f"SETS TO {15 if m.group(2) else 25}"
    sets, pts = f.get("sets"), f.get("pts")
    fmt = ((f"{sets} SETS" if f.get("mode") == "all" else f"BEST OF {sets}") if sets else "")
    return fmt, (f"SETS TO {pts}" if pts else "")


def event_name(folder):
    """The tournament / event name the owner gives at the start of the workflow (2026-10-06),
    saved by prepare-match.py setup as <match folder>\\event.txt. '' when none."""
    try:
        return open(os.path.join(folder, "event.txt"), encoding="utf-8").read().strip()     # as typed (the screen uses sentence case, 2026-12-24)
    except Exception:
        return ""


def _names():
    clubs, overrides = [], {}
    try:
        for line in open(os.path.join(WORK, "team-logos", "intro-names.txt"), encoding="utf-8"):
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            if s.lower().startswith("club:"):
                clubs.append(s[5:].strip())
            elif "=" in s:
                a, b = s.split("=", 1)
                overrides[a.strip()] = b.strip()
    except FileNotFoundError:
        pass
    return clubs, overrides


def _mmss(sec):
    t = int(round(sec))
    return f"{t // 3600}:{t % 3600 // 60:02d}:{t % 60:02d}" if t >= 3600 else f"{t // 60}:{t % 60:02d}"


# 2026-10-21: logos must LOOK the same size on the intro / FINAL too. The
# templates show the whole image ("contain"), so padding in a PNG made a logo smaller.
# Each logo is copied as a square whose VISIBLE drawing (logo_sizes.ink_box, near-black
# left out) is LOGO_FILL of the height x its optical factor (team-logos\logo-sizes.txt),
# centred. The file name carries a hash, so a changed logo/factor re-renders the cache.
LOGO_FILL, LOGO_MAX_W = 0.78, 0.86


def _norm_logo(src, logos_dir):
    import sys
    if WORK not in sys.path:
        sys.path.insert(0, WORK)
    import logo_sizes
    from PIL import Image
    W0, H0, x0, y0, x1, y1 = logo_sizes.ink_box(src)
    f = logo_sizes.factor(src)
    tag = hashlib.sha1(f"{os.path.getmtime(src)}|{os.path.getsize(src)}|{f}|{LOGO_FILL}|{LOGO_MAX_W}|v1".encode()).hexdigest()[:8]
    stem = os.path.splitext(os.path.basename(src))[0].lower()
    name = f"{stem}-{tag}.png"
    dst = os.path.join(logos_dir, name)
    if not os.path.exists(dst):
        vw, vh = max(1, x1 - x0), max(1, y1 - y0)
        side = max(vh / (LOGO_FILL * f), vw / LOGO_MAX_W)
        im = Image.open(src).convert("RGBA")
        k = min(1.0, 1024 / side)                       # keep the copy <= 1024 px
        im = im.resize((max(1, round(im.width * k)), max(1, round(im.height * k))), Image.LANCZOS)
        S = max(1, round(side * k))
        can = Image.new("RGBA", (S, S), (0, 0, 0, 0))
        can.paste(im, (round(S / 2 - (x0 + x1) / 2 * k), round(S / 2 - (y0 + y1) / 2 * k)), im)
        can.save(dst)
        for old in os.listdir(logos_dir):               # tidy older copies of the same logo
            if old != name and re.fullmatch(re.escape(stem) + r"-[0-9a-f]{8}\.png", old):
                try:
                    os.remove(os.path.join(logos_dir, old))
                except OSError:
                    pass
    return name


def intro_name2(p):
    """2026-11-09: the intro shows the opponent's age group ("Lakeview Lightning 15U") when the match
    folder has youtube-age.txt (--age) and the name doesn't already end with it. The scoreboard keeps the short name."""
    name = p["team2"]
    try:
        age = open(os.path.join(p["folder"], "youtube-age.txt"), encoding="utf-8").read().strip()
    except Exception:
        return name
    if not age:
        return name
    import re as _re
    base = _re.sub(r"\s+\d{1,2}\s*[uU]$", "", name.rstrip())   # name already carries an age group -> --age wins
    return f"{base} {age}"


def _flow(events):
    """2026-12-24: the lead after every point, one list per set (+ = team 1 ahead), for the line on the
    FINAL screen. events = [sec, set, s1, s2, ...]; the same "real point" rule as make-bookends.py plan.
    Anything unexpected -> [] and the screen leaves the line out."""
    try:
        sets, prev = {}, None
        for e in events or []:
            k = (e[1], e[2], e[3])
            if prev is not None and k != prev and e[2] + e[3] > 0:
                sets.setdefault(e[1], []).append(int(e[2]) - int(e[3]))
            prev = k
        return [sets[s] for s in sorted(sets)]
    except (TypeError, ValueError, IndexError, KeyError):
        return []


def build_data(kind, p, logo_for, tdir):
    info = json.load(open(globals().get("INFO_PATH") or os.path.join(WORK, "youtube-info.json"), encoding="utf-8"))
    fmt, detail = _format(info)
    clubs, overrides = _names()
    os.makedirs(os.path.join(tdir, "logos"), exist_ok=True)

    def team(name):
        lg = logo_for(name)
        if lg and os.path.exists(lg):
            try:
                return {"name": name, "logo": "logos/" + _norm_logo(lg, os.path.join(tdir, "logos"))}
            except Exception as e:
                print(f"logo sizing skipped for {name}: {e}")
            dst = os.path.join(tdir, "logos", os.path.basename(lg))
            if not os.path.exists(dst) or os.path.getmtime(dst) != os.path.getmtime(lg):
                shutil.copy2(lg, dst)
            return {"name": name, "logo": "logos/" + os.path.basename(lg)}
        return {"name": name, "logo": None}

    d = {"season": _season(p["date"]), "team1": team(p["team1"]), "team2": team(p["team2"]),
         "date": _date(p["date"]), "format": fmt, "detail": detail, "clubs": clubs, "overrides": overrides}
    if kind == "intro":
        d["team2"]["name"] = intro_name2(p)          # 2026-11-09: logo still looked up by the plain name
    if kind == "summary":
        # 2026-10-06: the FINAL screen's bottom line is "date \u00b7 event" \u2014 no
        # "BEST OF 3 \u00b7 SETS TO 25" (obvious from the table). No event given: a
        # scrimmage still says SCRIMMAGE, a match shows the date alone.
        ev = event_name(os.path.dirname(info["matchFile"]))
        d.update({"format": ev or ("SCRIMMAGE" if fmt == "SCRIMMAGE" else ""), "detail": ""})
        st = p["stats"]
        d.update({"sets": st["sets"], "won": st["won"], "winner": st.get("winner", 0),
                  "decidedBy": st.get("decided_by", "sets"), "total": st["total"], "run": st["run"],
                  "lead": st["lead"], "matchTime": _mmss(st["match_time"]), "flow": _flow(info.get("events"))})
    return d


# ---------------------------------------------------------------- RENDER
def _tree_hash(tdir):
    h = hashlib.sha1()
    for f in sorted(os.listdir(tdir)):
        if f.endswith((".html", ".js", ".css")) and f != "match.js":
            h.update(f.encode()); h.update(open(os.path.join(tdir, f), "rb").read())
    return h.hexdigest()


def _frames(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_packets",
                        "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0", path],
                       capture_output=True, text=True, creationflags=NOWIN)
    return int(r.stdout.strip() or 0)


def _raw(kind, data, log):
    """render (or reuse) the template's moving part -> path, frame count"""
    tdir = os.path.join(HF, "team-intro" if kind == "intro" else "team-final")
    os.makedirs(RAW, exist_ok=True)
    key = hashlib.sha1((json.dumps(data, sort_keys=True) + _tree_hash(tdir)).encode()).hexdigest()
    # 2026-11-23 (speed review #2): one cached render PER MATCH DATA (was one slot per kind), so run-tournament can
    # render every match's intro/FINAL ahead (prewarm-bookends.py) and setup just reuses it
    out = os.path.join(RAW, f"{kind}-{key[:16]}.mov")
    busy = os.path.join(RAW, f"_busy-{kind}-{key[:16]}.txt")
    t_w = time.time()
    def _mine():
        try:
            return open(busy).read().strip() == str(os.getpid())
        except OSError:
            return False
    while not os.path.exists(out) and os.path.exists(busy) and not _mine() \
            and time.time() - os.path.getmtime(busy) < 15 * 60 \
            and time.time() - t_w < 10 * 60:          # the head start is drawing this very screen -> wait, don't redo it
        time.sleep(3)
    if time.time() - t_w > 5:
        log(f"{kind}: waited {time.time() - t_w:.0f} s for the head-start render")
    if os.path.exists(out):
        n = _frames(out)
        if n:
            log(f"{kind}: reusing the render already made for this match ({n} frames)")
            return out, n
    # each render draws from its own copy of the template, so two renders at once can't swap match data
    import shutil as _sh
    open(busy, "w").write(str(os.getpid()))
    # 2026-11-23: a head-start (prewarm) render never runs at the same time as a setup render - when one HyperFrames
    # render finishes, one running beside it can be cancelled ("render_cancelled_parent_exited", seen twice in the
    # head-start tests). Setup's own intro + FINAL still render side by side (as approved in Oct); the prewarm render
    # holds _render.lock and starts only while no setup render is busy; a setup render waits while the lock is held.
    rlock = os.path.join(RAW, "_render.lock")
    pre = bool(globals().get("PREWARM"))
    t_l = time.time()
    def _others():
        return [f for f in glob.glob(os.path.join(RAW, "_busy-*.txt")) if f != busy
                and time.time() - os.path.getmtime(f) < 15 * 60]
    def _lock_fresh():
        try:
            return time.time() - os.path.getmtime(rlock) < 12 * 60
        except OSError:
            return False
    while time.time() - t_l < 15 * 60:
        if pre:
            if _others():
                time.sleep(2); continue
            try:
                fd = os.open(rlock, os.O_CREAT | os.O_EXCL | os.O_WRONLY); os.write(fd, f"{os.getpid()} {kind}".encode()); os.close(fd)
            except FileExistsError:
                if not _lock_fresh():
                    try:
                        os.remove(rlock)
                    except OSError:
                        pass
                time.sleep(2); continue
            if _others():                             # a setup render started at the same moment: let it go first
                os.remove(rlock); time.sleep(2); continue
            break
        else:
            if _lock_fresh():
                time.sleep(2); continue
            break
    if time.time() - t_l > 5:
        log(f"{kind}: waited {time.time() - t_l:.0f} s for another animation render to finish")
    work = os.path.join(RAW, f"_tpl-{kind}-{os.getpid()}-{int(time.time())}")
    _sh.copytree(tdir, work)
    tdir_tpl, tdir = tdir, work
    open(os.path.join(tdir, "match.js"), "w", encoding="utf-8").write(
        "// written by hf-bookends.py for this match\nwindow.MATCH = " + json.dumps(data, ensure_ascii=False) + ";\n")
    final_out, out = out, os.path.join(RAW, f"_part-{kind}-{os.getpid()}-{key[:8]}.mov")   # not matched by the prune
    env = dict(os.environ, HYPERFRAMES_SKIP_SKILLS="1", NO_COLOR="1")
    t0 = time.time()
    # The templates are laid out at 3840x2160 (#scene zoom 2), so Chrome draws 4K
    # directly and the fast drawElement capture can run (measured 2026-10-04 on the
    # PC: intro 39 s vs 73 s with --resolution 4k upscaling; identical pictures).
    try:
        r = subprocess.run([NPX, "--yes", HF_PKG, "render", "--fps", f"{FPS_NUM}/{FPS_DEN}", "--format", "mov",
                            "--workers", WORKERS, "--experimental-fast-capture=true", "--quiet", "--output", out],
                           cwd=tdir, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=900, creationflags=NOWIN)
    except BaseException:
        for f_ in ([rlock] if pre else [busy]):        # never leave the lock behind; a head start keeps its busy marker
            # through its retry (prewarm.py clears it) so setup waits for the retry instead of redrawing
            try:
                os.remove(f_)
            except OSError:
                pass
        _sh.rmtree(tdir, ignore_errors=True)
        raise
    _sh.rmtree(tdir, ignore_errors=True)
    n = _frames(out) if os.path.exists(out) else 0
    for f_ in ([rlock] + ([busy] if (r.returncode == 0 and n) else [])) if pre else [busy]:
        try:
            os.remove(f_)
        except OSError:
            pass
    if r.returncode != 0 or not n:
        tail = " ".join(((r.stdout or "") + (r.stderr or "")).split())[-300:]
        raise RuntimeError(f"HyperFrames render stopped (code {r.returncode}): {tail}")
    try:
        os.replace(out, final_out)                    # whole file in one step: a reader never sees half a render
    except OSError:
        if not os.path.exists(final_out):
            raise
        os.remove(out)                                # another render of the same data won the race - same picture
    out = final_out
    keep = sorted(glob.glob(os.path.join(RAW, f"{kind}-*.mov")), key=os.path.getmtime)
    for old in keep[:-16]:                            # keep the newest 16 per kind (~a few tournaments)
        try:
            os.remove(old)
        except OSError:
            pass
    log(f"{kind}: HyperFrames render {n} frames in {time.time() - t0:.0f} s")
    return out, n


def _ffmpeg(args, n_expected, out):
    tmp = out[:-4] + ".part.mov"
    r = subprocess.run(["ffmpeg", "-y", "-v", "error"] + args + ["-frames:v", str(n_expected), "-r", f"{FPS_NUM}/{FPS_DEN}"]
                       + ENC + [tmp], capture_output=True, text=True, creationflags=NOWIN)
    got = _frames(tmp) if os.path.exists(tmp) else 0
    if r.returncode != 0 or got != n_expected:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise RuntimeError(f"assembling stopped: wrote {got} of {n_expected} frames ({(r.stderr or '')[-200:]})")
    try:
        os.replace(tmp, out)
    except OSError:
        os.remove(tmp)
        raise RuntimeError(f"{os.path.basename(out)} is in use (already placed in Resolve?) - remove it from the timeline and media pool, then render again")


# ------------------------------------------------------------------ FAST ASSEMBLY (2026-10-26 perf)
# The ProRes 4444 encode runs at ~11 fps at 4K, and up to 90 % of a bookend is ONE
# still frame repeated (intro hold, FINAL pad, last camera frame under the FINAL).
# ProRes is intra-only and prores_ks is deterministic, so a still frame is encoded
# ONCE and its packet is repeated by stream copy (concat demuxer). Decoded frames are
# bit-identical to the one-pass encode (checked with ffmpeg -f md5 on the PC).
# Any problem -> the old one-pass encode runs instead (same file as before).
def _piece(args, n, path):
    r = subprocess.run(["ffmpeg", "-y", "-v", "error"] + args + ["-frames:v", str(n), "-r", f"{FPS_NUM}/{FPS_DEN}"]
                       + ENC + [path], capture_output=True, text=True, creationflags=NOWIN)
    got = _frames(path) if os.path.exists(path) else 0
    if r.returncode != 0 or got != n:
        raise RuntimeError(f"piece {os.path.basename(path)}: {got} of {n} frames ({(r.stderr or '')[-150:]})")


def _assemble(pieces, n_expected, out):
    """pieces: [(ffmpeg input+filter args, frames, repeat)] -> out (ProRes, stream-copied together)"""
    work = out[:-4] + ".pieces"
    shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work)
    try:
        lines = []
        for i, (args, n, rep) in enumerate(pieces):
            if n <= 0 or rep <= 0:
                continue
            pth = os.path.join(work, f"p{i}.mov")
            _piece(args, n, pth)
            lines += ["file '" + pth.replace("'", "'\\''") + "'"] * rep
        lst = os.path.join(work, "list.txt")
        open(lst, "w", encoding="utf-8").write("\n".join(lines) + "\n")
        tmp = out[:-4] + ".part.mov"
        r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", lst, "-map", "0:v",
                            "-c", "copy", "-vendor", "apl0", tmp], capture_output=True, text=True, creationflags=NOWIN)
        got = _frames(tmp) if os.path.exists(tmp) else 0
        if r.returncode != 0 or got != n_expected:
            if os.path.exists(tmp):
                os.remove(tmp)
            raise RuntimeError(f"joining: {got} of {n_expected} frames ({(r.stderr or '')[-150:]})")
        try:
            os.replace(tmp, out)
        except OSError:
            os.remove(tmp)
            raise RuntimeError(f"{os.path.basename(out)} is in use (already placed in Resolve?) - remove it from the timeline and media pool, then render again")
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _trim(a, b=None):
    return f"trim=start_frame={a}" + (f":end_frame={b}" if b is not None else "") + ",setpts=PTS-STARTPTS,"


def intro_pieces(raw, m, n, k):
    extra = n - m
    return [(["-i", raw, "-vf", _trim(0, k + 1) + TO_OUT], k + 1, 1),
            (["-i", raw, "-vf", _trim(k, k + 1) + TO_OUT], 1, extra),        # the hold: one frame, repeated
            (["-i", raw, "-vf", _trim(k + 1) + TO_OUT], m - k - 1, 1)]


def summary_pieces(raw, m, n, hold, png):
    mb, pad = min(n, m), max(0, n - m)
    if hold <= 0:
        return [(["-i", raw, "-vf", "setpts=N/FRAME_RATE/TB," + TO_OUT], mb, 1),
                (["-i", raw, "-vf", _trim(m - 1, m) + TO_OUT], 1, pad)]
    a = n - hold
    base = f"tpad=stop_mode=clone:stop={pad},setpts=N/FRAME_RATE/TB"
    fc = (f"[0:v]{base},format=rgba,split[x][y];[x]trim=end_frame={a},setpts=PTS-STARTPTS[a];"
          f"[y]trim=start_frame={a},setpts=PTS-STARTPTS[b];"
          f"[1:v]scale=3840:2160,format=rgba,trim=end_frame={hold},setpts=N/FRAME_RATE/TB[bg];"
          f"[bg][b]overlay=format=auto,format=rgba[c];[a][c]concat=n=2:v=1,setpts=N/FRAME_RATE/TB," + TO_OUT)
    loop_png = ["-loop", "1", "-framerate", f"{FPS_NUM}/{FPS_DEN}", "-i", png]
    c_plain = max(0, min(a, n) - m)                  # past the animation, before the camera frame starts
    c_bg = n - max(m, a) if n > m else 0             # past the animation, over the last camera frame
    last = f"[0:v]{_trim(m - 1, m)}format=rgba"
    return [(["-i", raw] + loop_png + ["-filter_complex", fc], mb, 1),
            (["-i", raw, "-vf", _trim(m - 1, m) + "format=rgba," + TO_OUT], 1, c_plain),
            (["-i", raw] + loop_png + ["-filter_complex",
              f"{last}[t];[1:v]scale=3840:2160,format=rgba,trim=end_frame=1,setpts=PTS-STARTPTS[bg];"
              f"[bg][t]overlay=format=auto,format=rgba," + TO_OUT], 1, c_bg)]


def _fast_or_old(pieces, old_args, n, out, log):
    t = time.time()
    try:
        _assemble(pieces, n, out)
        log(f"  assembled {sum(p[1] for p in pieces if p[2] > 0)} encoded + repeated stills = {n} frames in {time.time() - t:.0f} s")
    except Exception as e:
        log(f"  fast assembly failed ({str(e)[:120]}) - one-pass encode instead")
        _ffmpeg(old_args, n, out)



def render(kind, p, log, logo_for):
    t0 = time.time()
    tdir = os.path.join(HF, "team-intro" if kind == "intro" else "team-final")
    if not os.path.isdir(tdir):
        raise RuntimeError(f"template folder missing: {tdir}")
    if kind == "intro":
        it = p["intro"]
        out = os.path.join(p["folder"], "intro-overlay.mov")
        if not it["enabled"]:
            if os.path.exists(out):
                os.remove(out)
            log("INTRO SKIPPED")
            return True
        raw, m = _raw("intro", build_data("intro", p, logo_for, tdir), log)
        n = it["n_frames"]
        k = int(round((BUILD_S + RAW_HOLD_S / 2) * FPS))        # a frame inside the baked-in hold
        extra = n - m
        if extra < 0:
            raise RuntimeError(f"planned intro ({n} frames) is shorter than its animation ({m})")
        _fast_or_old(intro_pieces(raw, m, n, k),
                     ["-i", raw, "-vf", f"loop=loop={extra}:size=1:start={k},setpts=N/FRAME_RATE/TB," + TO_OUT], n, out, log)
        log(f"INTRO READY (HyperFrames, {n} frames, hold {it.get('hold_s', 0):.1f} s, {time.time() - t0:.0f} s) \u2014 {out}")
        return True

    sm = p["summary"]
    out = os.path.join(p["folder"], "summary-overlay.mov")
    raw, m = _raw("summary", build_data("summary", p, logo_for, tdir), log)
    n, hold = sm["n_frames"], sm.get("hold_frames", 0)
    pad = max(0, n - m)
    base = f"tpad=stop_mode=clone:stop={pad},setpts=N/FRAME_RATE/TB"
    if hold <= 0:
        _fast_or_old(summary_pieces(raw, m, n, 0, None), ["-i", raw, "-vf", base + "," + TO_OUT], n, out, log)
    else:
        # camera stopped before the summary ended: the last camera frame sits under
        # the screen for the frames past the footage (the classic summary did the same)
        last_clip = p["clips"][-1][0]
        png = os.path.join(RAW, "last-frame.png")
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-sseof", "-1", "-i", last_clip, "-update", "1", png],
                       creationflags=NOWIN)
        a = n - hold
        fc = (f"[0:v]{base},format=rgba,split[x][y];[x]trim=end_frame={a},setpts=PTS-STARTPTS[a];"
              f"[y]trim=start_frame={a},setpts=PTS-STARTPTS[b];"
              f"[1:v]scale=3840:2160,format=rgba,trim=end_frame={hold},setpts=N/FRAME_RATE/TB[bg];"
              f"[bg][b]overlay=format=auto,format=rgba[c];[a][c]concat=n=2:v=1,setpts=N/FRAME_RATE/TB," + TO_OUT)
        _fast_or_old(summary_pieces(raw, m, n, hold, png),
                     ["-i", raw, "-loop", "1", "-framerate", f"{FPS_NUM}/{FPS_DEN}", "-i", png, "-filter_complex", fc], n, out, log)
    log(f"SUMMARY READY (HyperFrames, {n} frames, {hold} held, {time.time() - t0:.0f} s) \u2014 {out}")
    return True
