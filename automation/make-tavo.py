"""
Home Team — game-play-only video for TAVO (AI stats), 2026-09-28 (the owner approved).

TAVO's season budget is 120 hours of video and 20 GB per upload, so this makes a
separate, trimmed 1080p file straight from the camera files (no Resolve, no
scoreboard, no intro/summary):

  * each set runs from 1 minute before its first point to 5 seconds after its
    last point; the set breaks in between are cut out (overlapping pieces merge)
  * 1920x1080, same frame rate as the camera (59.94), H.264 ~12 Mbps (~5.4 GB/hour),
    camera audio AAC 160k, fast-start MP4
  * output: <match folder>\\<date> <team1> vs <team2> - TAVO.mp4
    the owner uploads it to TAVO himself.

  C:\\Python314\\python.exe make-tavo.py            (uses youtube-info.json from apply-match)
  OFF by default since 2026-10-06 (the coach picks which games go to TAVO): setup runs it
  only with PM_TAVO = True. For an older match later, point it at that match's snapshot:
    env TAVO_INFO=<match folder>\\_workflow\\youtube-info.json  python make-tavo.py
  env TAVO_BEFORE / TAVO_AFTER override the 60 s / 5 s margins (tests only)

Log: tavo-log.txt next to this script ("TAVO READY ..." or "*** TAVO FAILED").
Tries GPU decode+encode first (NVIDIA), falls back to CPU if that fails.
"""
import glob, json, os, re, shutil, subprocess, sys, time

# No console windows for ffmpeg/ffprobe/python helpers on Windows (2026-10-01:
# every call used to flash a black window). Applies to all subprocess calls here.
if os.name == "nt" and not getattr(subprocess.Popen, "_no_window", False):
    class _NoWindowPopen(subprocess.Popen):
        _no_window = True
        def __init__(self, *a, **k):
            k.setdefault("creationflags", 0x08000000)   # CREATE_NO_WINDOW
            super().__init__(*a, **k)
    subprocess.Popen = _NoWindowPopen


WORK = r"C:\Users\YOURNAME\scoreboard-pipeline"
INFO = os.environ.get("TAVO_INFO") or os.path.join(WORK, "youtube-info.json")
LOG = os.path.join(WORK, "tavo-log.txt")
FPS_NUM, FPS_DEN = 60000, 1001
BEFORE = float(os.environ.get("TAVO_BEFORE", 60))    # 1 min before each set's first point (2026-09-28; was 2 min)
AFTER = float(os.environ.get("TAVO_AFTER", 5))
MAX_GB = 19.5
# 2026-10-26 (MYVB tournament): TAVO_4K=1 keeps 3840x2160 (H.264 ~40 Mbps, ~18 GB/hour - a
# 40-min match ~12 GB, under TAVO's 20 GB per upload); TAVO_BRIGHT=1 = the YouTube "brighter" look
# (slope 1.06 / power 0.85) on the luma, full frame; TAVO_CUT_TIMEOUTS=1 cuts the time-outs exactly
# like the YouTube video (the match's _workflow\bookends.json "timeout" cuts).
# defaults since 2026-10-26 afternoon: 4K + time-outs cut ON (set "0" to turn off); brightening
# only when asked (run-tournament / run-match set TAVO_BRIGHT=1 when the YouTube picture choice is "brighter")
K4 = os.environ.get("TAVO_4K", "1") != "0"
BRIGHT = os.environ.get("TAVO_BRIGHT") == "1"
CUT_TO = os.environ.get("TAVO_CUT_TIMEOUTS", "1") != "0"
OUT_W, OUT_H = (3840, 2160) if K4 else (1920, 1080)
# 2026-10-26 (TAVO accepts H.265): H.265 by default - ~40 % faster at 4K (the H.264 encoder was
# the bottleneck) and ~25 % smaller; TAVO_CODEC=h264 for the old H.264 files
HEVC = os.environ.get("TAVO_CODEC", "hevc").lower() != "h264"
# 2026-10-26 perf test (20 s of the Oct 25 Maverick clip, 4K60, brightened): p5 15.8 s, p4 12.1 s
# (-23 %), same size, SSIM 0.98255 vs 0.98259 against a near-lossless reference -> p4 by default
PRESET = os.environ.get("TAVO_PRESET", "p4")
AB_LUT = None   # set in main(): the YouTube video's auto-brightness (2026-12-06, the owner: TAVO must match the YouTube look)


def lut_for(sl, pw):
    """luma curve = Resolve's CDL slope/power; chroma x slope^power so colour matches the RGB CDL too
    (2026-12-06 test, Dec 5 Eastview/Fury frames: luma-only lost ~15 % saturation; with this the mean difference
    to the Resolve-style RGB result is ~1.3/255). _overlay_check\\tavo-look\\"""
    k = round(sl ** pw, 3)
    uv = f"clip((val-128)*{k}+128\\,16\\,240)"
    return (f"lutyuv=y='clip(((pow(clip((val-16)/219\\,0\\,1)*{sl}\\,{pw}))*219+16)\\,16\\,235)'"
            f":u='{uv}':v='{uv}'")


LUT = lut_for(1.06, 0.85)   # the "brighter" picture option (was luma-only before 2026-12-06)
PIC_VF = None                # set in main(): the YouTube picture choice's zoom (+ its brightness), CPU filters


def picture_choice(folder):
    """2026-12-06 ("use the YouTube edit - zoomed or brightened - for all TAVO versions"): the picture
    choice run-match / run-tournament applied to the YouTube video, from <folder>\\_workflow\\picture-choice.json
    {"label", "zoom", "slope", "power", "anchor"}. Launched by prepare-match setup (no TAVO_INFO) the choice is
    made later, so wait for the file (max 45 min, then fall back with a *** line)."""
    pf = os.path.join(folder, "_workflow", "picture-choice.json")
    if "TAVO_INFO" not in os.environ:
        t0 = time.time()
        while not os.path.exists(pf) and time.time() - t0 < 45 * 60:
            if t0 and time.time() - t0 < 1:
                log("waiting for the YouTube picture choice (picture-choice.json) …")
            time.sleep(15)
        if not os.path.exists(pf):
            log("*** no picture-choice.json after 45 min - TAVO uses auto brightness only, no zoom")
    try:
        j = json.load(open(pf, encoding="utf-8"))
        return float(j.get("zoom", 1)), float(j.get("slope", 1)), float(j.get("power", 1)), j.get("anchor", "top"), j.get("label", "")
    except Exception:
        return None


def zoom_vf(z, anchor, look):
    """same framing as run-match apply_picture: ZoomX/Y = z, Tilt keeps the top / bottom edge or the centre"""
    w, h = int(3840 / z) // 2 * 2, int(2160 / z) // 2 * 2
    x = (3840 - w) // 2
    y = {"top": 0, "bottom": 2160 - h}.get(anchor, (2160 - h) // 2 // 2 * 2)
    if str(anchor).startswith("xy:"):            # 2026-12-08: auto_zoom framing (x / y: 0 = left / top edge kept)
        fx, fy = (float(v) for v in anchor[3:].split(","))
        x, y = int(fx * (3840 - w)) // 2 * 2, int(fy * (2160 - h)) // 2 * 2
    f = ["format=nv12", f"crop={w}:{h}:{x}:{y}", "scale=3840:2160:flags=bicubic" if K4 else "scale=1920:1080:flags=bicubic"]
    return ",".join(f + ([look] if look else []))


def auto_bright_lut(folder):
    """2026-12-06: every TAVO file gets the same brightness as the YouTube video. Uses the match's own
    <folder>\\_workflow\\auto-bright.json (written by run-match). Off only with TAVO_AUTO_BRIGHT=0, with
    auto-bright.txt = off, or when TAVO_BRIGHT=1 (the "brighter" picture choice) already applies."""
    if BRIGHT or os.environ.get("TAVO_AUTO_BRIGHT", "1") == "0":
        return None, "brightness: " + ("YouTube 'brighter' choice" if BRIGHT else "as filmed (TAVO_AUTO_BRIGHT=0)")
    try:
        if open(os.path.join(WORK, "auto-bright.txt"), encoding="utf-8").read().strip().lower() == "off":
            return None, "brightness: as filmed (auto-bright.txt = off)"
    except Exception:
        pass
    try:
        j = json.load(open(os.path.join(folder, "_workflow", "auto-bright.json"), encoding="utf-8"))
        sl, pw = float(j.get("slope", 1)), float(j.get("power", 1))
    except Exception:
        return None, "brightness: as filmed (no auto-bright.json for this match)"
    if sl == 1 and pw == 1:
        return None, "brightness: as filmed (YouTube video unchanged too)"
    return lut_for(sl, pw), f"brightness: matches the YouTube video (slope {sl} power {pw})"


def log(msg, mode="a"):
    with open(LOG, mode, encoding="utf-8") as f:
        f.write(time.strftime("%H:%M:%S ") + msg + "\n")
    print(msg, flush=True)


def ts(sec):
    sec = int(round(sec)); h, m, s = sec // 3600, sec % 3600 // 60, sec % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def camera_clips(folder):
    files = [f for f in glob.glob(os.path.join(folder, "*")) if re.match(r"DJI_.*\.(mp4|mov)$", os.path.basename(f), re.I)]
    def chap(p):
        m = re.search(r"_(\d{4})_", os.path.basename(p)); return (int(m.group(1)) if m else 0, os.path.basename(p))
    out = []
    for f in sorted(files, key=chap):
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=nb_frames",
                            "-of", "json", f], capture_output=True, text=True)
        out.append((f, int(json.loads(r.stdout)["streams"][0]["nb_frames"]) * FPS_DEN / FPS_NUM))
    return out


def segments(ev, E):
    """[start, end] video seconds per set, merged where they overlap."""
    segs = []
    for s in sorted({e[1] for e in ev}):
        pts = [e[0] for e in ev if e[1] == s and e[2] + e[3] > 0]      # real points only (not the 0-0 set start)
        if pts:
            segs.append([max(0.0, pts[0] - BEFORE), min(E, pts[-1] + AFTER)])
    if not segs:
        return [[0.0, E]]
    merged = [segs[0]]
    for a, b in segs[1:]:
        if a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return merged


def pieces(segs, clips):
    """split timeline segments into (file, in, out) per camera file"""
    out, t0 = [], 0.0
    for f, d in clips:
        for a, b in segs:
            lo, hi = max(a, t0), min(b, t0 + d)
            if hi - lo > 0.05:
                out.append((f, lo - t0, hi - t0))
        t0 += d
    return out


def _vf_for(src):
    """TAVO_VF for every piece, else tavo-vf.json next to the clips for the listed clips only (2026-11-01)"""
    vf = os.environ.get("TAVO_VF")
    if vf:
        return vf
    cf = os.path.join(os.path.dirname(src), "clip-fix.txt")     # 2026-11-02: same file as the YouTube video
    if os.path.exists(cf):
        j = json.load(open(cf, encoding="utf-8"))
        if any(k in os.path.basename(src) for k in j.get("clips", [])):
            z = float(j.get("zoom", 1)); sl = float(j.get("slope", 1)); pw = float(j.get("power", 1))
            w, h = int(3840 / z) // 2 * 2, int(2160 / z) // 2 * 2
            cx, cy = 1920 - float(j.get("pan", 0)) / z, 1080 + float(j.get("tilt", 0)) / z
            x, y = int(round(min(max(cx - w / 2, 0), 3840 - w))), int(round(min(max(cy - h / 2, 0), 2160 - h)))
            f = [f"crop={w}:{h}:{x}:{y}", "scale=3840:2160:flags=bicubic" if K4 else "scale=1920:1080:flags=bicubic"]
            if sl != 1 or pw != 1:
                e = f"clip(pow(val/255*{sl}\\,{pw})*255\\,0\\,255)"
                f += ["format=rgb24", f"lutrgb=r='{e}':g='{e}':b='{e}'"]
            return ",".join(f)
    pf = os.path.join(os.path.dirname(src), "tavo-vf.json")
    if os.path.exists(pf):
        j = json.load(open(pf, encoding="utf-8"))
        if any(k in os.path.basename(src) for k in j.get("clips", [])):
            return j["vf"]
    return PIC_VF


def encode(src, a, b, dst, gpu):
    if HEVC:
        rate = ["-b:v", "30M", "-maxrate", "45M", "-bufsize", "60M"] if K4 else ["-b:v", "8M", "-maxrate", "12M", "-bufsize", "16M"]
        codec = ["-c:v", "hevc_nvenc", "-preset", PRESET, "-rc", "vbr"] + rate + ["-g", "120", "-profile:v", "main", "-tag:v", "hvc1"]
    else:
        rate = ["-b:v", "40M", "-maxrate", "55M", "-bufsize", "80M", "-level", "5.2"] if K4 else \
               ["-b:v", "12M", "-maxrate", "16M", "-bufsize", "24M"]
        codec = ["-c:v", "h264_nvenc", "-preset", PRESET, "-rc", "vbr"] + rate + ["-g", "120", "-profile:v", "high"]
    common = ["-map", "0:v:0", "-map", "0:a:0"] + codec + [
              "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-movflags", "+faststart", dst]
    vf = _vf_for(src)  # optional picture tweak (zoom/brightness), CPU filters after GPU decode (2026-10-06;
                       # 2026-11-01: per-clip via <match folder>\tavo-vf.json {"clips": [...], "vf": "..."})
    if vf:
        cmd = ["ffmpeg", "-y", "-v", "error"] + (["-hwaccel", "cuda"] if gpu else []) + [
               "-ss", f"{a:.3f}", "-to", f"{b:.3f}", "-i", src, "-vf", vf + ",format=yuv420p"] + common
    elif gpu:
        sc = "scale_cuda=format=nv12" if K4 else "scale_cuda=1920:1080:format=nv12"
        if BRIGHT or AB_LUT:
            sc += ",hwdownload,format=nv12," + (LUT if BRIGHT else AB_LUT)
        cmd = ["ffmpeg", "-y", "-v", "error", "-hwaccel", "cuda", "-hwaccel_output_format", "cuda",
               "-ss", f"{a:.3f}", "-to", f"{b:.3f}", "-i", src, "-vf", sc] + common
    else:
        sc = "format=yuv420p" if K4 else "scale=1920:1080:flags=bicubic,format=yuv420p"
        if BRIGHT or AB_LUT:
            sc += "," + (LUT if BRIGHT else AB_LUT)
        cmd = ["ffmpeg", "-y", "-v", "error", "-ss", f"{a:.3f}", "-to", f"{b:.3f}", "-i", src, "-vf", sc] + common
    return subprocess.run(cmd, capture_output=True, text=True)


def tavo_suffix(folder):
    """2026-11-22 (FIXES-TODO #20): the same opponent twice in a day gave the same TAVO name. Default suffix =
    the stage from event.txt ("<event> \u00b7 Pool Play") + the match time from the folder name ("... 0859 vs ..."):
    " (Pool Play, 08h59)" or " (08h59)". TAVO_SUFFIX still overrides it."""
    if "TAVO_SUFFIX" in os.environ:
        return re.sub(r'[:<>"/\\|?*]', "h", os.environ["TAVO_SUFFIX"])   # 2026-12-06: no Windows-illegal characters
    parts = [os.environ["TAVO_STAGE"].strip()] if os.environ.get("TAVO_STAGE", "").strip() else []   # from run-tournament --stage
    if not parts:
        try:
            ev = open(os.path.join(folder, "event.txt"), encoding="utf-8").read().strip()
            if " \u00b7 " in ev:
                parts.append(ev.split(" \u00b7 ")[-1].strip())
        except Exception:
            pass
    mt = re.search(r"\d{4}-\d{2}-\d{2} (\d{2})(\d{2}) vs ", os.path.basename(folder.rstrip("\\/")))
    if mt:
        parts.append(f"{mt.group(1)}h{mt.group(2)}")   # 2026-12-06: NOT ":" - on NTFS it hid the video in a stream of a file named "...(Play Off, 17"
    return f" ({', '.join(parts)})" if parts else ""


def main():
    info = json.load(open(INFO, encoding="utf-8"))
    folder = os.path.dirname(info["matchFile"])
    out = os.path.join(folder, f'{info["date"]} {info["team1"]} vs {info["team2"]} - TAVO{tavo_suffix(folder)}.mp4')
    # never overwrite a TAVO file (2026-10-06): an existing one -> " v2", " v3", ...
    k = 2
    while os.path.exists(out):
        out = os.path.join(folder, f'{info["date"]} {info["team1"]} vs {info["team2"]} - TAVO v{k}.mp4'); k += 1
    log(f"make-tavo: {folder}", "w")
    global AB_LUT, PIC_VF, BRIGHT
    pc = picture_choice(folder)
    if pc and (pc[0] != 1 or pc[1] != 1 or pc[2] != 1):
        z, sl, pw, anchor, label = pc
        BRIGHT = False                              # the choice file wins over TAVO_BRIGHT
        if sl != 1 or pw != 1:
            look, lline = lut_for(sl, pw), f"slope {sl} power {pw}"
        else:                                       # zoom only: the YouTube video keeps its auto brightness
            look, lline = auto_bright_lut(folder)
        if z != 1:
            PIC_VF = zoom_vf(z, anchor, look)
            log(f"picture: same as the YouTube video - {label} (zoom {z}, {anchor} edge kept; {lline})")
        else:
            AB_LUT = look
            log(f"picture: same as the YouTube video - {label} ({lline})")
    else:
        AB_LUT, abline = auto_bright_lut(folder)
        log(abline)
    clips = camera_clips(folder)
    E = sum(d for _, d in clips)
    segs = segments(info["events"], E)
    if CUT_TO:                                       # 2026-10-26: same time-out cuts as the YouTube video
        bk = None
        for cand in (os.path.join(folder, "_workflow", "bookends.json"), os.path.join(WORK, "bookends.json")):
            try:
                j = json.load(open(cand, encoding="utf-8"))
                if os.path.normcase(j.get("folder", "")) == os.path.normcase(folder):
                    bk = j; break
            except Exception:
                pass
        tcuts = [(c["out_s"], c["in_s"]) for c in (bk or {}).get("cuts", []) if c.get("kind") == "timeout"]
        if bk is None:
            log("*** no bookends.json for this match - time-outs NOT cut")
        for ca, cb in tcuts:
            nxt = []
            for a, b in segs:
                if cb <= a or ca >= b:
                    nxt.append([a, b])
                else:
                    if ca > a: nxt.append([a, ca])
                    if cb < b: nxt.append([cb, b])
            segs = nxt
        log(f"time-outs cut: {len(tcuts)}")
    keep = sum(b - a for a, b in segs)
    log("keeping " + ", ".join(f"{ts(a)}–{ts(b)}" for a, b in segs)
        + f" = {ts(keep)} of {ts(E)} recorded (cut {ts(E - keep)})")
    tmp = os.path.join(folder, "_tavo_tmp")
    shutil.rmtree(tmp, ignore_errors=True); os.makedirs(tmp)
    t0 = time.time()
    gpu = True
    parts = []
    for k, (f, a, b) in enumerate(pieces(segs, clips)):
        dst = os.path.join(tmp, f"p{k:03d}.mp4")
        r = encode(f, a, b, dst, gpu)
        if r.returncode != 0 and gpu:
            log("GPU path failed, using CPU decode: " + r.stderr.strip()[-200:])
            gpu = False
            r = encode(f, a, b, dst, gpu)
        if r.returncode != 0:
            log("*** TAVO FAILED encoding " + os.path.basename(f) + ": " + r.stderr.strip()[-400:])
            return 1
        parts.append(dst)
        log(f"  piece {k + 1}: {os.path.basename(f)} {a:.1f}–{b:.1f} s")
    lst = os.path.join(tmp, "list.txt")
    with open(lst, "w", encoding="utf-8") as fh:
        for p in parts:
            fh.write("file '" + p.replace("'", "'\\''") + "'\n")
    r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", lst, "-c", "copy"]
                       + (["-tag:v", "hvc1"] if HEVC else []) + ["-movflags", "+faststart", out], capture_output=True, text=True)
    if r.returncode != 0:
        log("*** TAVO FAILED joining: " + r.stderr.strip()[-400:])
        return 1
    shutil.rmtree(tmp, ignore_errors=True)
    p = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration,size:stream=codec_name,width,height",
                                   "-of", "json", out], capture_output=True, text=True).stdout)
    dur, gb = float(p["format"]["duration"]), int(p["format"]["size"]) / 1e9
    v = [s for s in p["streams"] if s.get("width")][0]
    ok = abs(dur - keep) < 1.5 + 0.1 * len(segs) and v["width"] == OUT_W and v["height"] == OUT_H and gb < MAX_GB
    log(f"{os.path.basename(out)}: {ts(dur)} ({dur:.1f} s, expected {keep:.1f}), {gb:.2f} GB, "
        f"{v['codec_name']} {v['width']}x{v['height']}, {'GPU' if gpu else 'CPU'}, {time.time() - t0:.0f} s")
    log(("TAVO READY — " if ok else "*** TAVO CHECK FAILED — ") + out)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
