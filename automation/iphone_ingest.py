"""
iPhone clips -> the pipeline, with NO video re-encode (2026-12-17, the owner: "add the iPhone videos to this workflow so
it's done the most efficient without any conversion"). Replaces iphone-conform.py (GPU re-encode, an away tournament).

    C:\\Python314\\python.exe iphone_ingest.py [--no-usb] [--since-days 3]     -> iphone-ingest-log.txt

1. USB-C: when an iPhone is connected (unlocked, "Trust this computer" accepted), every video in its DCIM from the
   last --since-days days that is not in the inbox yet is copied to  E:\\iPhone inbox  (originals, untouched).
   Files the owner copies there himself (Explorer, iCloud) are handled the same way.
2. Each new inbox video becomes  E:\\iPhone card\\DCIM\\100IPHONE\\DJI_<start, PC local time>_<IMG no.>_D.MP4  - the
   "virtual card" copy-card.py / preflight.py find like an SD card:
   * VIDEO: lossless remux. The iPhone records "60 fps" with ~1 in 200 frames slightly long (real rate ~59.976).
     Every frame is kept bit-for-bit and given steady 59.94 timestamps (what the whole pipeline uses). Checked:
     same frame count, same decoded pictures, rotation flag kept (the phone is mounted upside down: -180).
   * AUDIO: stretched by the same ~0.05 % (inaudible, pitch kept) so it lines up with the 59.94 video to the
     frame, AAC 320 kbps. So fix-audio / whistle / export need no changes.
   * "<clip>.iphone" beside it: source, real length, and a real-time -> video-time table ("warp").
     camera-time.py and sync-check.py use it to put the score taps (phone clock = real time) on the right frame.
3. Ledger E:\\iPhone card\\ingested.json (name|size -> clip): nothing is done twice; nothing is ever deleted.
"""
import argparse, bisect, datetime, glob, json, os, re, shutil, subprocess, sys, time

W = r"C:\Users\YOURNAME\scoreboard-pipeline"
FF = r"C:\ffmpeg\bin\ffmpeg.exe"; FP = r"C:\ffmpeg\bin\ffprobe.exe"
INBOX = r"E:\iPhone inbox"
DRIVE_UP = "F:\\My Drive\\iPhone match clips"   # 2026-12-17: when travelling - upload from the iPhone's Google Drive app
CARD = r"E:\iPhone card"
CARD_DIR = os.path.join(CARD, "DCIM", "100IPHONE")
LEDGER = os.path.join(CARD, "ingested.json")
LOG = os.path.join(W, "iphone-ingest-log.txt")
NW = 0x08000000
FPS_NUM, FPS_DEN = 60000, 1001
VIDEO_EXT = (".mov", ".mp4")
MIN_S = 20.0              # shorter clips (pocket recordings, the 0.3 s IMG_0033) are skipped
RATE_TOL = 0.006          # source must be within 0.6 % of 59.94 (iPhone "60" = 59.976; 30 fps clips are refused)
WARP_STEP = 60            # frames between warp table points


SAY = [None]       # run(say=...) also sends each line to the run's status file (watchdog sees progress)


def log(m):
    line = time.strftime("%H:%M:%S ") + m
    if SAY[0] and SAY[0] is not log:
        try:
            SAY[0]("iPhone: " + m.strip())
        except Exception:
            pass
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass
    print(m, flush=True)


# ---------------------------------------------------------------- used by camera-time.py / sync-check.py
def sidecar(clip):
    """the .iphone beside a pipeline clip, or None (DJI clip)"""
    p = clip + ".iphone"
    try:
        return json.load(open(p, encoding="utf-8"))
    except (OSError, ValueError):
        return None


def to_video_s(sc, real_s):
    """real seconds since the clip started -> seconds on the clip's 59.94 timeline (piecewise linear)"""
    if not sc:
        return real_s
    w = sc["warp"]
    xs = [p[0] for p in w]
    i = bisect.bisect_right(xs, real_s) - 1
    i = max(0, min(i, len(w) - 2))
    (x0, y0), (x1, y1) = w[i], w[i + 1]
    return y0 + (real_s - x0) * ((y1 - y0) / (x1 - x0) if x1 > x0 else 1.0)


# ---------------------------------------------------------------- USB (Windows shell, MTP)
PS_LIST = r"""
$ErrorActionPreference = 'Stop'
$sh = New-Object -ComObject Shell.Application
$pc = $sh.NameSpace(17)
$out = @()
foreach ($dev in $pc.Items()) {
  if ($dev.Name -notmatch 'iPhone') { continue }
  $st = $dev.GetFolder.Items() | Select-Object -First 1
  if (-not $st) { $out += 'LOCKED|' + $dev.Name; continue }
  $dcim = $st.GetFolder.Items() | Where-Object { $_.Name -eq 'DCIM' } | Select-Object -First 1
  if (-not $dcim) { $out += 'LOCKED|' + $dev.Name; continue }
  foreach ($d in $dcim.GetFolder.Items()) {
    foreach ($f in $d.GetFolder.Items()) {
      if ($f.Name -match '\.(MOV|MP4)$') {
        $out += 'FILE|' + $d.Name + '|' + $f.Name + '|' + $f.ExtendedProperty('System.Size') + '|' + ([datetime]$f.ExtendedProperty('System.DateModified')).ToString('o')
      }
    }
  }
}
$out -join "`n"
"""

PS_COPY = r"""
param([string]$sub, [string]$name, [string]$dest)
$sh = New-Object -ComObject Shell.Application
$pc = $sh.NameSpace(17)
foreach ($dev in $pc.Items()) {
  if ($dev.Name -notmatch 'iPhone') { continue }
  $st = $dev.GetFolder.Items() | Select-Object -First 1
  $dcim = $st.GetFolder.Items() | Where-Object { $_.Name -eq 'DCIM' } | Select-Object -First 1
  $d = $dcim.GetFolder.Items() | Where-Object { $_.Name -eq $sub } | Select-Object -First 1
  $f = $d.GetFolder.Items() | Where-Object { $_.Name -eq $name } | Select-Object -First 1
  if ($f) { $sh.NameSpace($dest).CopyHere($f, 16 + 4 + 1024); 'STARTED' } else { 'NOTFOUND' }
  break
}
"""


def ps(script, *args, timeout=300):
    r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
                        "& {" + script + "}" + "".join(f" '{a}'" for a in args)],
                       capture_output=True, text=True, timeout=timeout, creationflags=NW)
    return r.stdout.strip(), r.stderr.strip()


RESERVE = 60e9            # keep this much free on E: for the match exports (~24 GB per 50-min match)


def space_ok(need, what):
    """2026-12-17: E: holds the inbox original AND the remux - never fill the drive the exports need"""
    try:
        free = shutil.disk_usage("E:\\").free
    except OSError:
        return True
    if free - need < RESERVE:
        log(f"*** NOT ENOUGH SPACE on E: for {what}: {free / 1e9:.0f} GB free, needs {need / 1e9:.0f} GB + "
            f"{RESERVE / 1e9:.0f} GB kept for exports - free up space (iPhone inbox / old originals) and run again")
        return False
    return True


def usb_copy(since_days):
    """copy new iPhone videos into the inbox. Returns (iphone_found, copied, note)"""
    try:
        out, err = ps(PS_LIST, timeout=600)
    except Exception as e:
        return False, 0, f"USB check failed ({type(e).__name__})"
    lines = [l for l in out.splitlines() if l.strip()]
    if any(l.startswith("LOCKED|") for l in lines) and not any(l.startswith("FILE|") for l in lines):
        return True, 0, "iPhone connected but locked or not trusted - unlock it and tap Trust"
    files = []
    for l in lines:
        if l.startswith("FILE|"):
            _, sub, name, size, mod = l.split("|", 4)
            try:
                files.append((sub, name, int(size or 0), datetime.datetime.fromisoformat(mod[:19])))
            except ValueError:
                pass
    if not lines:
        return False, 0, ""
    cut = datetime.datetime.now() - datetime.timedelta(days=since_days)
    want = [f for f in files if f[3] >= cut and f[2] > 0]
    new = [f for f in want if not (os.path.exists(os.path.join(INBOX, f[1])) and os.path.getsize(os.path.join(INBOX, f[1])) == f[2])]
    if new:
        log(f"copying {len(new)} new video(s), {sum(f[2] for f in new) / 1e9:.1f} GB, from the iPhone over USB-C ...")
    os.makedirs(INBOX, exist_ok=True)
    copied = 0
    for sub, name, size, _ in sorted(want, key=lambda x: x[1]):
        dst = os.path.join(INBOX, name)
        if os.path.exists(dst) and os.path.getsize(dst) == size:
            continue
        if os.path.exists(dst):
            log(f"*** {name}: a different file of that name is already in the inbox - left alone")
            continue
        if not space_ok(size * 2, name):
            break
        t0 = time.time()
        res, err = ps(PS_COPY, sub, name, INBOX, timeout=120)
        if "STARTED" not in res:
            log(f"*** {name}: copy from the iPhone did not start ({(res or err)[:120]})"); continue
        last, still = -1, time.time()                  # CopyHere returns at once - wait for the full size
        while True:
            time.sleep(2)
            cur = os.path.getsize(dst) if os.path.exists(dst) else 0
            if cur == size:
                break
            if cur != last:
                last, still = cur, time.time()
            elif time.time() - still > 180:
                log(f"*** {name}: copy from the iPhone stalled at {cur / 1e9:.2f} of {size / 1e9:.2f} GB"); break
        if os.path.exists(dst) and os.path.getsize(dst) == size:
            copied += 1
            log(f"  from iPhone: {name} {size / 1e9:.2f} GB in {time.time() - t0:.0f} s "
                f"({size / 1e6 / max(time.time() - t0, 0.1):.0f} MB/s)")
    return True, copied, f"{len(want)} video(s) from the last {since_days} days on the iPhone, {copied} copied now"


# ---------------------------------------------------------------- remux
def drive_copy(since_days):
    """2026-12-17 (an away tournament: clips came down from iCloud / Drive by clicking through Chrome - slow and token-heavy):
    videos the owner uploads to My Drive\\iPhone match clips (Google Drive app on the iPhone) are synced to F: by Google
    Drive for desktop; new ones are copied into the inbox. A file appears there only once its upload has finished."""
    if not os.path.isdir(DRIVE_UP):
        try:
            os.makedirs(DRIVE_UP, exist_ok=True)        # so the folder shows up in his Drive app
        except OSError:
            return 0
    cut = time.time() - since_days * 86400
    n = 0
    for f in sorted(glob.glob(os.path.join(DRIVE_UP, "*"))):
        if not f.lower().endswith(VIDEO_EXT):
            continue
        try:
            st_ = os.stat(f)
        except OSError:
            continue
        if st_.st_mtime < cut and st_.st_ctime < cut:
            continue
        dst = os.path.join(INBOX, os.path.basename(f))
        if os.path.exists(dst):
            if os.path.getsize(dst) != st_.st_size:
                log(f"*** {os.path.basename(f)}: a different file of that name is already in the inbox - left alone")
            continue
        os.makedirs(INBOX, exist_ok=True)
        t0 = time.time()
        try:
            shutil.copyfile(f, dst + ".part")
            if os.path.getsize(dst + ".part") != st_.st_size:
                raise OSError("size changed while copying")
            os.replace(dst + ".part", dst)
        except OSError as e:
            log(f"*** {os.path.basename(f)}: copy from Google Drive failed ({e}) - will retry")
            try:
                os.remove(dst + ".part")
            except OSError:
                pass
            continue
        n += 1
        log(f"  from Google Drive: {os.path.basename(f)} {st_.st_size / 1e9:.2f} GB in {time.time() - t0:.0f} s")
    return n


def probe_json(path, args):
    r = subprocess.run([FP, "-v", "error"] + args + ["-of", "json", path], capture_output=True, text=True,
                       timeout=600, creationflags=NW)
    return json.loads(r.stdout or "{}")


def source_info(src):
    j = probe_json(src, ["-select_streams", "v:0", "-show_entries",
                         "stream=codec_name,nb_frames,duration,time_base,has_b_frames:stream_side_data=rotation"
                         ":format_tags=com.apple.quicktime.creationdate,creation_time"])
    s = (j.get("streams") or [{}])[0]
    tags = (j.get("format") or {}).get("tags") or {}
    rot = 0
    for sd in s.get("side_data_list") or []:
        if "rotation" in sd:
            rot = int(sd["rotation"])
    when = tags.get("com.apple.quicktime.creationdate") or tags.get("creation_time")
    return s, rot, when


def start_epoch(when, src):
    if when:
        w = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", when.replace("Z", "+00:00"))
        try:
            return datetime.datetime.fromisoformat(w).timestamp()
        except ValueError:
            pass
    return os.path.getmtime(src)


def frame_times(src, tb):
    """real times (s) of the frames a player shows. 2026-12-17: the iPhone's edit list hides the last ~1-1.5 s of some
    clips (IMG_0030: 61771 frames in the file, 61680 shown) - those packets come flagged 'discard' and are left out.
    Returns None if a hidden frame sits anywhere but the end (not seen so far - then the clip is refused)."""
    r = subprocess.run([FP, "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts,flags", "-of", "csv=p=0", src],
                       capture_output=True, text=True, timeout=1200, creationflags=NW)
    pk = []
    for l in r.stdout.split():
        a = l.split(",")
        if a[0].lstrip("-").isdigit():
            pk.append((int(a[0]), "D" in (a[-1] if len(a) > 1 else "")))
    pk.sort()
    keep = [p for p, d in pk if not d]
    first_d = next((i for i, (_, d) in enumerate(pk) if d), len(pk))
    if any(not d for _, d in pk[first_d:]):
        return None
    num, den = (int(v) for v in tb.split("/"))
    return [(p - keep[0]) * num / den for p in keep]


def ingest_one(src, ledger):
    name = os.path.basename(src)
    s, rot, when = source_info(src)
    codec = s.get("codec_name")
    if codec not in ("hevc", "h264"):
        log(f"  {name}: skipped (video codec {codec})"); return None
    n = int(s.get("nb_frames") or 0)            # frames in the file (the shown count comes from frame_times below)
    real = float(s.get("duration") or 0)
    if real < MIN_S or n == 0:
        log(f"  {name}: skipped ({real:.1f} s - too short to be a match clip)"); return None
    rate = n / real
    if abs(rate / (FPS_NUM / FPS_DEN) - 1) > RATE_TOL:
        return conform_one(src, name, rate, when, ledger)
    if int(s.get("has_b_frames") or 0):
        log(f"  {name}: note - B-frames in the stream (not seen on the iPhone 18 Pro so far); checking extra carefully")
    t0 = start_epoch(when, src)
    num = re.search(r"(\d{4})(?=\.\w+$)", name)
    seq = num.group(1) if num else "0001"
    out_name = f"DJI_{datetime.datetime.fromtimestamp(t0).strftime('%Y%m%d%H%M%S')}_{seq}_D.MP4"
    os.makedirs(CARD_DIR, exist_ok=True)
    out = os.path.join(CARD_DIR, out_name)
    if os.path.exists(out):
        log(f"*** {name}: {out_name} already exists (from another file) - left alone"); return None
    if not space_ok(os.path.getsize(src), name):
        return "SPACE"
    times = frame_times(src, s["time_base"])
    if not times or len(times) < 0.98 * n:
        log(f"*** {name}: hidden frames in the middle of the clip (or none readable) - left out"); return None
    if len(times) != n:
        log(f"  {name}: {n - len(times)} hidden frame(s) at the end (the phone's stop) left out, like any player does")
    n = len(times)
    tl = n * FPS_DEN / FPS_NUM
    real_end = times[-1] + (times[-1] - times[-2] if n > 1 else 1 / 60)
    warp = [[round(times[k], 5), round(k * FPS_DEN / FPS_NUM, 5)] for k in range(0, n, WARP_STEP)]
    warp.append([round(real_end, 5), round(tl, 5)])
    tempo = real_end / tl                                    # < 1: audio slowed by ~0.05 % to the video's length
    part = out + ".part.mp4"
    bsf = "hevc_mp4toannexb" if codec == "hevc" else "h264_mp4toannexb"
    t1 = time.time()
    p1 = subprocess.Popen([FF, "-v", "error", "-i", src, "-map", "0:v:0", "-frames:v", str(n), "-c", "copy", "-bsf:v", bsf,
                           "-f", codec, "-"],
                          stdout=subprocess.PIPE, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=NW)
    cmd = [FF, "-y", "-v", "error"]
    if rot:
        cmd += ["-display_rotation", str(-rot)]
    cmd += ["-r", f"{FPS_NUM}/{FPS_DEN}", "-f", codec, "-i", "-", "-i", src,
            "-filter_complex", f"[1:a:0]atempo={tempo:.8f},aresample=48000,apad,atrim=0:{tl:.6f}[a]",
            "-map", "0:v:0", "-map", "[a]", "-c:v", "copy", "-tag:v", "hvc1" if codec == "hevc" else "avc1",
            "-c:a", "aac", "-b:a", "320k", "-ar", "48000", "-ac", "2", "-video_track_timescale", str(FPS_NUM),
            "-movflags", "+faststart", "-f", "mp4", part]
    p2 = subprocess.run(cmd, stdin=p1.stdout, capture_output=True, text=True, creationflags=NW)
    p1.stdout.close(); p1.wait()
    if p2.returncode != 0 or p1.returncode != 0:
        log(f"*** {name}: remux failed: {p2.stderr[-300:]}")
        if os.path.exists(part): os.remove(part)
        return None
    # checks: steady 59.94, every frame there, same rotation, same video data, audio as long as the video
    j = probe_json(part, ["-show_entries", "stream=codec_type,r_frame_rate,nb_frames,duration:stream_side_data=rotation"])
    v = [x for x in j.get("streams", []) if x.get("codec_type") == "video"][0]
    a = [x for x in j.get("streams", []) if x.get("codec_type") == "audio"][0]
    vrot = 0
    for sd in v.get("side_data_list") or []:
        if "rotation" in sd:
            vrot = int(sd["rotation"])
    problems = []
    if v.get("r_frame_rate") != f"{FPS_NUM}/{FPS_DEN}": problems.append(f"rate {v.get('r_frame_rate')}")
    if int(v.get("nb_frames") or 0) != n: problems.append(f"frames {v.get('nb_frames')} vs {n}")
    if vrot != rot: problems.append(f"rotation {vrot} vs {rot}")
    if abs(float(a.get("duration") or 0) - tl) > 0.05: problems.append(f"audio {a.get('duration')} s vs video {tl:.3f} s")
    if not problems:
        h = []
        for f_ in (src, part):
            r = subprocess.run([FF, "-v", "error", "-noautorotate", "-i", f_, "-map", "0:v:0", "-frames:v", "120", "-f", "md5", "-"],
                               capture_output=True, text=True, timeout=300, creationflags=NW)
            h.append(r.stdout.strip())
        if not h[0] or h[0] != h[1]:
            problems.append("pictures differ from the original")
    if problems:
        log(f"*** {name}: check failed ({'; '.join(problems)}) - left out, original untouched")
        os.remove(part); return None
    os.replace(part, out)
    os.utime(out, (t0 + real_end, t0 + real_end))
    sc = {"source": name, "source_size": os.path.getsize(src), "start_epoch": t0, "creationdate": when,
          "real_s": round(real_end, 5), "video_s": round(tl, 5), "frames": n, "rotation": rot,
          "audio_tempo": round(tempo, 8), "made": time.strftime("%Y-%m-%d %H:%M:%S"), "warp": warp}
    json.dump(sc, open(out + ".iphone", "w", encoding="utf-8"))
    ledger[f"{name}|{os.path.getsize(src)}"] = out_name
    json.dump(ledger, open(LEDGER, "w", encoding="utf-8"), indent=0)
    log(f"  {name} -> {out_name}: {n} frames kept, {real_end:.2f} s real -> {tl:.2f} s at 59.94 "
        f"({(tl - real_end) * 1000:+.0f} ms), rotation {rot}, {time.time() - t1:.0f} s")
    return out


def conform_one(src, name, rate, when, ledger):
    """2026-12-17 fallback: a clip that is NOT ~60 fps (e.g. the iPhone dropped to 30 fps in a dim gym with Auto FPS on)
    can't be remuxed to 59.94 - it is re-encoded on the GPU instead (old iphone-conform.py method: fps filter keeps
    real time, 60 Mbps HEVC), so the run never waits for a clip that will never come."""
    t0 = start_epoch(when, src)
    num = re.search(r"(\d{4})(?=\.\w+$)", name)
    out_name = f"DJI_{datetime.datetime.fromtimestamp(t0).strftime('%Y%m%d%H%M%S')}_{num.group(1) if num else '0001'}_D.MP4"
    os.makedirs(CARD_DIR, exist_ok=True)
    out = os.path.join(CARD_DIR, out_name)
    if os.path.exists(out):
        log(f"*** {name}: {out_name} already exists (from another file) - left alone"); return None
    log(f"  {name}: {rate:.2f} fps, not 60 - converting it to 59.94 on the GPU (set Auto FPS off on the iPhone)")
    part = out + ".part.mp4"; t1 = time.time()
    r = subprocess.run([FF, "-y", "-v", "error", "-i", src, "-map", "0:v:0", "-map", "0:a:0", "-vf", f"fps={FPS_NUM}/{FPS_DEN}",
                        "-c:v", "hevc_nvenc", "-preset", "p5", "-rc", "vbr", "-b:v", "60M", "-maxrate", "90M", "-bufsize", "120M",
                        "-tag:v", "hvc1", "-c:a", "aac", "-b:a", "320k", "-ac", "2", "-movflags", "+faststart", part],
                       capture_output=True, text=True, creationflags=NW)
    if r.returncode != 0:
        log(f"*** {name}: conversion failed: {r.stderr[-300:]}")
        if os.path.exists(part): os.remove(part)
        return None
    j = probe_json(part, ["-select_streams", "v:0", "-show_entries", "stream=r_frame_rate,nb_frames,duration"])
    v = (j.get("streams") or [{}])[0]
    d = float(v.get("duration") or 0)
    if v.get("r_frame_rate") != f"{FPS_NUM}/{FPS_DEN}" or d <= 0:
        log(f"*** {name}: conversion check failed ({v})"); os.remove(part); return None
    os.replace(part, out)
    os.utime(out, (t0 + d, t0 + d))
    sc = {"source": name, "source_size": os.path.getsize(src), "start_epoch": t0, "creationdate": when, "real_s": round(d, 5),
          "video_s": round(d, 5), "frames": int(v.get("nb_frames") or 0), "conformed": True, "source_fps": round(rate, 3),
          "made": time.strftime("%Y-%m-%d %H:%M:%S"), "warp": [[0.0, 0.0], [round(d, 5), round(d, 5)]]}
    json.dump(sc, open(out + ".iphone", "w", encoding="utf-8"))
    ledger[f"{name}|{os.path.getsize(src)}"] = out_name
    json.dump(ledger, open(LEDGER, "w", encoding="utf-8"), indent=0)
    log(f"  {name} -> {out_name}: converted ({rate:.2f} -> 59.94 fps, real time kept), {time.time() - t1:.0f} s")
    return out


def pending():
    """inbox videos not ingested yet"""
    try:
        ledger = json.load(open(LEDGER, encoding="utf-8"))
    except (OSError, ValueError):
        ledger = {}
    out = []
    for f in sorted(glob.glob(os.path.join(INBOX, "*"))):
        if f.lower().endswith(VIDEO_EXT) and f"{os.path.basename(f)}|{os.path.getsize(f)}" not in ledger:
            out.append(f)
    return out, ledger


def run(use_usb=True, since_days=3, say=log):
    """USB copy + remux of everything new. Returns a one-line summary ("" when there was nothing to do)."""
    note = ""
    SAY[0] = say if say is not log else None
    if use_usb:
        found, copied, note = usb_copy(since_days)
        if note and found:
            say("iPhone: " + note)
    try:
        dn = drive_copy(since_days)
        if dn:
            say(f"iPhone: {dn} clip(s) copied from Google Drive (My Drive\\iPhone match clips)")
    except Exception as e:
        say(f"iPhone: Google Drive folder check failed ({e!r:.80})")
    todo, ledger = pending()
    done = skipped = 0
    for f in todo:
        if f"{os.path.basename(f)}|{os.path.getsize(f)}" in ledger:
            continue
        res = ingest_one(f, ledger)
        if res == "SPACE":
            break                                   # retried on the next check, once space is freed
        if res:
            done += 1
        else:
            skipped += 1
            ledger[f"{os.path.basename(f)}|{os.path.getsize(f)}"] = None    # don't retry a refused file every minute
            json.dump(ledger, open(LEDGER, "w", encoding="utf-8"), indent=0)
    SAY[0] = None
    if done or skipped:
        return f"iPhone clips ready: {done} new" + (f", {skipped} left out (see iphone-ingest-log.txt)" if skipped else "")
    return note if "locked" in note else ""


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-usb", action="store_true")
    ap.add_argument("--since-days", type=float, default=3)
    a = ap.parse_args()
    log("iphone_ingest " + time.strftime("%Y-%m-%d %H:%M"))
    s = run(not a.no_usb, a.since_days)
    log("INGEST DONE" + (": " + s if s else ": nothing new"))
