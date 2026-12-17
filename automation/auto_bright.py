"""
Automatic brightness per match (2026-11-22, the owner: "different gyms will have different lightings").

the owner films at ISO 1600 / 1/120 (the camera has no ISO 2500 step). Once per match, during setup:
  1. sample ~20 frames spread over the match's camera clips (ffmpeg, small size)
  2. measure the brighter parts (90th percentile below the top 10 %: walls, lines, jerseys - not the floor, whose
     colour differs per gym; no ceiling lights) -> in linear light
  3. compare with the target the owner approved (Nov 21 ISO 1600 footage + 2/3 stop = the iso-preview look)
  4. lift (max +2/3 stop) or tone down (max -1 stop); left as filmed when less than 0.35 stop too dark (Nov 19
     Polar, +0.29, looked fine) or less than 0.25 stop too bright (2026-12-08: the owner films at ISO 3200 every time now)
  5. clip guard: less lift if more than 3 % of the picture would turn pure white
-> one CDL (slope + power) for every camera clip of the match (no pumping), result in <folder>\\_workflow\\auto-bright.json

    python auto_bright.py "<match folder>" [...]       -> measures + prints the decision (changes nothing)
    python auto_bright.py --calibrate "<f1>" "<f2>" ... -> sets the target from approved ISO 1600 matches (+2/3 stop)

Off switch: W\\auto-bright.txt = off.  Settings: W\\auto-bright-config.json.
"""
import glob, json, math, os, subprocess, sys, time
from concurrent.futures import ThreadPoolExecutor
import numpy as np

W = os.path.dirname(os.path.abspath(__file__))
FF = r"C:\ffmpeg\bin\ffmpeg.exe"; FP = r"C:\ffmpeg\bin\ffprobe.exe"
NW = 0x08000000
CFG = os.path.join(W, "auto-bright-config.json")
SWITCH = os.path.join(W, "auto-bright.txt")
DEFAULT = {"target_lin": None, "max_up": 2 / 3, "max_down": 1.0, "dead": 0.35, "dead_down": 0.25, "clip_max_pct": 3.0, "frames": 20}
SW, SH = 480, 270


def cfg():
    c = dict(DEFAULT)
    try:
        c.update(json.load(open(CFG, encoding="utf-8")))
    except Exception:
        pass
    return c


def iphone_footage(folder):
    """2026-12-17: True when the match's camera clips came from the iPhone (iphone_ingest.py '.iphone' timing file
    beside every clip). an away tournament: iPhone footage looked best left as filmed - no zoom, no brightness change -
    and this removes the framing question, so one-shot needs nothing from him. iphone_mode in the config = "on" to
    use the auto step on iPhone footage too."""
    import glob as _g
    try:
        cs = [c for c in _g.glob(os.path.join(folder, "DJI_*.MP4")) if not c.lower().endswith(".part")]
        return bool(cs) and all(os.path.exists(c + ".iphone") for c in cs)
    except Exception:
        return False


def enabled():
    try:
        return not open(SWITCH, encoding="utf-8").read().strip().lower().startswith("off")
    except Exception:
        return True


def lin(v):
    return np.where(v < 0.081, v / 4.5, ((v + 0.099) / 1.099) ** (1 / 0.45))


def enc(l):
    return np.where(l < 0.018, l * 4.5, 1.099 * np.maximum(l, 0) ** 0.45 - 0.099)


def clips(folder):
    return sorted(f for f in glob.glob(os.path.join(folder, "DJI_*.MP4")) if not f.lower().endswith(".part"))


def duration(f):
    r = subprocess.run([FP, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", f],
                       capture_output=True, text=True, creationflags=NW)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


def grab(f, t):
    r = subprocess.run([FF, "-v", "error", "-ss", f"{t:.2f}", "-i", f, "-frames:v", "1", "-vf", f"scale={SW}:{SH}",
                        "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True, creationflags=NW, timeout=60)
    if len(r.stdout) != SW * SH * 3:
        return None
    return np.frombuffer(r.stdout, np.uint8).reshape(SH, SW, 3).astype(np.float32) / 255


def sample(folder, n):
    cs = [(f, duration(f)) for f in clips(folder)]
    cs = [(f, d) for f, d in cs if d > 20]
    total = sum(d for _, d in cs)
    if not cs or total < 60:
        return []
    pts = []
    for k in range(n):                                  # evenly over the whole match, skipping the first/last 5 %
        x = total * (0.05 + 0.90 * (k + 0.5) / n)
        for f, d in cs:
            if x < d:
                pts.append((f, max(1.0, min(d - 1.0, x)))); break
            x -= d
    with ThreadPoolExecutor(4) as ex:
        ims = list(ex.map(lambda p: grab(*p), pts))
    return [i for i in ims if i is not None]


def court_lin(im):
    """2026-11-22 v2: the brighter parts of the picture (90th percentile below the top 10 % = walls, lines, white
    jerseys), not the floor median - floor colour differs per gym (Oakridge's darker wood read as 'very dark').
    On 20 past matches this ranks Oct 25 + Nov 21 dimmest and Nov 8 / Oct 13 / Oct 18 brightest."""
    y = 0.2126 * im[..., 0] + 0.7152 * im[..., 1] + 0.0722 * im[..., 2]
    return float(lin(np.percentile(y[int(SH * 0.10):, :], 90)))


_FIT = {}


def cdl_for(stops):
    """slope/power (Resolve CDL on the encoded picture) that best match 'stops' of exposure in linear light,
    with a soft shoulder above 70 % so highlights roll off instead of clipping hard"""
    key = round(stops, 3)
    if key in _FIT:
        return _FIT[key]
    x = np.linspace(0, 1, 256)
    L = lin(x) * 2 ** stops
    L = np.where(L > 0.7, 0.7 + 0.3 * (1 - np.exp(-(L - 0.7) / 0.3)), L)
    tgt = np.clip(enc(L), 0, 1)
    best = None
    for s in np.arange(0.70, 1.46, 0.01):
        y0 = np.clip(x * s, 0, 1)
        for p in np.arange(0.70, 1.31, 0.01):
            e = float(np.mean((y0 ** p - tgt) ** 2))
            if best is None or e < best[0]:
                best = (e, round(float(s), 2), round(float(p), 2))
    _FIT[key] = best[1:]
    return _FIT[key]


def apply_cdl(im, s, p):
    return np.clip(np.clip(im * s, 0, 1) ** p, 0, 1)


def measure(folder, c=None):
    c = c or cfg()
    ims = sample(folder, int(c["frames"]))
    if len(ims) < 5:
        return None, ims
    return float(np.exp(np.mean([math.log(max(court_lin(i), 1e-4)) for i in ims]))), ims


def decide(folder):
    """-> dict (stops, slope, power, note, line) or None when off / can't measure. Never changes the project."""
    t0 = time.time()
    c = cfg()
    if not enabled():
        return {"stops": 0.0, "slope": 1.0, "power": 1.0, "note": "off (auto-bright.txt)", "line": "brightness: as filmed (auto brightness is off)"}
    if iphone_footage(folder) and str(c.get("iphone_mode", "off")).lower() != "on":
        return {"stops": 0.0, "slope": 1.0, "power": 1.0, "note": "iPhone footage",
                "line": "brightness: as filmed (iPhone footage - the phone sets its own exposure)"}
    if not c.get("target_lin"):
        return {"stops": 0.0, "slope": 1.0, "power": 1.0, "note": "not calibrated", "line": "brightness: as filmed (auto brightness not calibrated)"}
    m, ims = measure(folder, c)
    if m is None:
        return {"stops": 0.0, "slope": 1.0, "power": 1.0, "note": f"couldn't measure ({len(ims)} frames)",
                "line": f"brightness: as filmed (couldn't measure - {len(ims)} frames read)"}
    need = math.log2(c["target_lin"] / m)
    stops = max(-c["max_down"], min(c["max_up"], need))
    note = ""
    # 2026-12-08 the owner now films at ISO 3200 every time and wants too-bright gyms toned down automatically:
    # darkening has its own, smaller dead zone (dead_down) and can go down to max_down (1 stop)
    dead = c.get("dead_down", c["dead"]) if need < 0 else c["dead"]
    if abs(need) < dead:
        stops, note = 0.0, "gym already looks right"
    elif need > c["max_up"] + 0.25:
        note = f"gym was very dark (needed +{need:.2f} stop, gave the maximum +{c['max_up']:.2f})"
    elif need > 0:
        note = "gym was dim"
    else:
        note = "gym was bright"
    s, p, clip = 1.0, 1.0, 0.0
    if stops:
        allpx = np.stack(ims)
        while True:                                     # clip guard
            s, p = cdl_for(stops)
            y = apply_cdl(allpx, s, p).max(axis=-1)
            clip = float((y > 0.98).mean() * 100) - float((allpx.max(axis=-1) > 0.98).mean() * 100)
            if stops <= 0 or clip <= c["clip_max_pct"] or stops < c["dead"]:
                break
            stops = round(stops - 0.05, 3)
            note += " (less lift: bright spots would turn white)" if "less lift" not in note else ""
        if 0 < stops < c["dead"]:
            stops, s, p = 0.0, 1.0, 1.0
            note = "slightly dim - not lifted: bright spots would turn white"
    sign = "+" if stops > 0 else ""
    line = (f"brightness: {sign}{stops:.2f} stop ({note}) - slope {s} power {p}" if stops
            else f"brightness: as filmed ({note})")
    return {"stops": round(stops, 3), "need": round(need, 3), "court_lin": round(m, 5), "target_lin": c["target_lin"],
            "slope": s, "power": p, "extra_white_pct": round(clip, 2), "frames": len(ims), "note": note, "line": line,
            "secs": round(time.time() - t0, 1)}


def run(folder):
    """measure once per match folder (cached in _workflow\\auto-bright.json, so a rebuild / crash recovery reuses it)"""
    wf = os.path.join(folder, "_workflow")
    out = os.path.join(wf, "auto-bright.json")
    try:
        old = json.load(open(out, encoding="utf-8"))
        if old.get("target_lin") == cfg().get("target_lin") and enabled():
            old["line"] += " (measured earlier)"
            return old
    except Exception:
        pass
    d = decide(folder)
    if d and d.get("court_lin"):
        os.makedirs(wf, exist_ok=True)
        json.dump(d, open(out, "w", encoding="utf-8"), indent=1)
    return d


def calibrate(folders):
    """target = the approved look: these ISO 1600 matches lifted by +2/3 stop (the owner approved iso-preview 2026-11-22)"""
    ms = []
    for f in folders:
        m, ims = measure(f)
        print(f"{os.path.basename(f)}: court {m}")
        if m:
            ms.append(m)
    t = float(np.exp(np.mean(np.log(ms)))) * 2 ** (2 / 3)
    c = cfg(); c["target_lin"] = round(t, 5); c["calibrated"] = time.strftime("%Y-%m-%d %H:%M") + f" from {len(ms)} matches (+2/3 stop)"
    json.dump(c, open(CFG, "w", encoding="utf-8"), indent=1)
    print("target_lin", c["target_lin"])


if __name__ == "__main__":
    a = sys.argv[1:]
    if a and a[0] == "--calibrate":
        calibrate(a[1:])
    else:
        for f in a:
            print(os.path.basename(f), json.dumps(decide(f)))
