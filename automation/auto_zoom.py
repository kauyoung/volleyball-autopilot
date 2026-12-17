"""
Automatic framing for 1x footage (2026-12-08, the owner: "I'll film at 1x from now on" - the camera's 2x is a soft crop;
1x + a smaller zoom in Resolve keeps more real detail and the framing can be fixed afterwards).

Per match:
  1. preview(folder, n)   right after the card copy / before setup: one frame at 1x, proposed framing
                          (gym memory, else the default 1.5x a little low) -> _overlay_check\\zoom\\zoom-check-<n>.jpg
                          + status line "ZOOM CHECK READY match n: <jpg>". Claude sends it to the owner and writes
                          W\\zoom-asked-<n>.txt.
  2. decide(folder, n)    just before the export (run-match apply_picture): the owner's answer in W\\zoom-answer-<n>.txt
                          ("ok", "wider", "tighter", "lower", "higher", "left", "right", "no zoom", "1.4", "z=1.4 y=0.6").
                          mode "ask" (approval, the owner 2026-12-08: "I'll approve it first"): waits up to wait_min after
                          zoom-asked-<n>.txt; no answer -> the SAFE framing (1.4x, a little low - errs wide). Preview never
                          sent -> safe framing + *** line. mode "auto": the proposal, no waiting.
  3. the framing goes into the picture choice (zoom + anchor "xy:x,y") -> Resolve ZoomX/Y + Pan + Tilt, TAVO crop,
     thumbnail candidates. Approved answers are remembered per gym (auto-zoom-gyms.json, matched by picture likeness).

x / y = where the crop sits: 0 = left / top edge kept, 0.5 = centre, 1 = right / bottom edge kept.
Off: W\\auto-zoom.txt = off (or env AUTO_ZOOM=off, run-match / run-tournament --no-zoom). Settings: auto-zoom-config.json.

    python auto_zoom.py preview "<match folder>" [n]      -> makes the preview (changes nothing in Resolve)
    python auto_zoom.py parse "<answer>"                  -> shows how an answer is read
"""
import glob, json, os, re, subprocess, sys, time

W = os.path.dirname(os.path.abspath(__file__))
FF = r"C:\ffmpeg\bin\ffmpeg.exe" if os.name == "nt" else "ffmpeg"
FP = r"C:\ffmpeg\bin\ffprobe.exe" if os.name == "nt" else "ffprobe"
NW = 0x08000000 if os.name == "nt" else 0
CFG = os.path.join(W, "auto-zoom-config.json")
SWITCH = os.path.join(W, "auto-zoom.txt")
GYMS = os.path.join(W, "auto-zoom-gyms.json")
OUTD = os.path.join(W, "_overlay_check", "zoom")
DEFAULT = {"mode": "ask", "default_zoom": 1.5, "default_x": 0.5, "default_y": 0.6,
           "safe_zoom": 1.4, "safe_x": 0.5, "safe_y": 0.6, "wait_min": 10,
           "step_zoom": 0.1, "step_pos": 0.15, "min_zoom": 1.0, "max_zoom": 2.0, "gym_match_min": 0.85}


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


def enabled(folder=None):
    if os.environ.get("AUTO_ZOOM", "").lower() in ("off", "0", "no"):
        return False
    if folder and iphone_footage(folder) and str(cfg().get("iphone_mode", "off")).lower() != "on":
        return False                                   # 2026-12-17: iPhone footage = as filmed (see iphone_footage)
    try:
        return open(SWITCH, encoding="utf-8").read().strip().lower().startswith("on")
    except Exception:
        return False                                   # no switch file = off (2x footage must never get zoomed again)


def ans_file(n):
    return os.path.join(W, f"zoom-answer-{n}.txt")


def asked_file(n):
    return os.path.join(W, f"zoom-asked-{n}.txt")


# ------------------------------------------------------------------ frames
def clips(folder):
    return sorted(f for f in glob.glob(os.path.join(folder, "DJI_*.MP4")) if not f.lower().endswith(".part"))


def duration(f):
    r = subprocess.run([FP, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", f],
                       capture_output=True, text=True, creationflags=NW)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


def grab(folder, out):
    cs = clips(folder)
    if not cs:
        raise RuntimeError("no DJI_*.MP4 clips in " + folder)
    c = cs[0] if len(cs) == 1 else max(cs[:2], key=os.path.getsize)
    d = duration(c)
    t = min(600.0, d * 0.5) if d else 5.0
    subprocess.run([FF, "-y", "-v", "error", "-ss", f"{t:.2f}", "-i", c, "-frames:v", "1", "-vf", "scale=1920:-2",
                    "-q:v", "2", out], check=True, creationflags=NW, timeout=120)
    return c, t


def signature(frames):
    """gym likeness (2026-12-08): per-pixel median of a few small frames (players move, the gym stays), blurred,
    edge picture 32 x 18, mean 0 / length 1. Tested: same spot 0.94, same gym other spot 0.82, other gyms <= 0.66"""
    import numpy as np
    from PIL import Image, ImageFilter
    arr = np.median(np.stack([np.asarray(f.convert("L").resize((160, 90)), np.float32) for f in frames]), 0)
    im = Image.fromarray(arr.astype(np.uint8)).filter(ImageFilter.GaussianBlur(1.5))
    v = np.asarray(im.filter(ImageFilter.FIND_EDGES).resize((32, 18)), np.float32).ravel()
    v = v - v.mean()
    n = float((v ** 2).sum()) ** 0.5 or 1.0
    return [round(float(x), 4) for x in v / n]


def sig_frames(clip, d, k=5):
    from PIL import Image
    import io
    out = []
    span = min(d, 1500.0) if d else 0
    for i in range(k):
        t = span * (0.15 + 0.7 * i / max(k - 1, 1)) if span else i
        r = subprocess.run([FF, "-v", "error", "-ss", f"{t:.2f}", "-i", clip, "-frames:v", "1", "-vf", "scale=640:-2",
                            "-f", "image2", "-c:v", "mjpeg", "-"], capture_output=True, creationflags=NW, timeout=90)
        if r.stdout:
            out.append(Image.open(io.BytesIO(r.stdout)).convert("RGB"))
    return out


def likeness(a, b):
    return float(sum(x * y for x, y in zip(a, b)))


def gyms():
    try:
        return json.load(open(GYMS, encoding="utf-8"))
    except Exception:
        return []


def best_gym(sig):
    best = (0.0, None)
    for g in gyms():
        s = likeness(sig, g.get("sig", []))
        if s > best[0]:
            best = (s, g)
    return best


def remember(folder, fr, sig, label=""):
    gs = [g for g in gyms() if g.get("folder") != folder]
    gs.append({"folder": folder, "label": label or os.path.basename(folder), "zoom": fr["zoom"], "x": fr["x"],
               "y": fr["y"], "sig": sig, "saved": time.strftime("%Y-%m-%d %H:%M")})
    json.dump(gs[-60:], open(GYMS, "w", encoding="utf-8"))


# ------------------------------------------------------------------ framing maths
def clamp(fr, c=None):
    c = c or cfg()
    z = min(max(float(fr["zoom"]), c["min_zoom"]), c["max_zoom"])
    return {"zoom": round(z, 3), "x": round(min(max(float(fr["x"]), 0.0), 1.0), 3),
            "y": round(min(max(float(fr["y"]), 0.0), 1.0), 3)}


def box(fr, w, h):
    """crop rectangle (x0, y0, x1, y1) of framing fr inside a w x h picture"""
    cw, ch = w / fr["zoom"], h / fr["zoom"]
    x0, y0 = fr["x"] * (w - cw), fr["y"] * (h - ch)
    return x0, y0, x0 + cw, y0 + ch


def describe(fr):
    if fr["zoom"] <= 1.0:
        return "no zoom (1x, as filmed)"
    v = "centred" if abs(fr["y"] - 0.5) < 0.05 else ("a little low" if 0.5 < fr["y"] <= 0.7 else
                                                     ("low" if fr["y"] > 0.7 else ("a little high" if fr["y"] >= 0.3 else "high")))
    hz = "" if abs(fr["x"] - 0.5) < 0.05 else (", moved left" if fr["x"] < 0.5 else ", moved right")
    return f"{round(fr['zoom'], 2):g}x, {v}{hz}"


def anchor_of(fr):
    return f"xy:{fr['x']:.3f},{fr['y']:.3f}"


def parse(txt, base, c=None):
    """the owner's words -> framing, starting from the proposal 'base'. Returns (framing, how-it-was-read)."""
    c = c or cfg()
    t = (txt or "").strip().lower()
    fr = dict(base)
    if not t:
        return clamp(fr, c), "empty answer - proposal kept"
    if re.search(r"\b(no zoom|none|as filmed|1x|1\.0x?|off)\b", t):
        return clamp({"zoom": 1.0, "x": 0.5, "y": 0.5}, c), "no zoom"
    kv = dict(x.split("=", 1) for x in re.sub(r"[,;]", " ", t).split() if "=" in x)
    read = []
    try:
        if kv:
            fr = {"zoom": float(kv.get("z", fr["zoom"])), "x": float(kv.get("x", fr["x"])), "y": float(kv.get("y", fr["y"]))}
            return clamp(fr, c), "exact numbers"
    except ValueError:
        pass
    m = re.search(r"(?<![\w.])([12](?:\.\d+)?)\s*x\b", t) or re.search(r"(?<![\w.])([12]\.\d+)(?![\w.])", t)
    if m:                                              # "1.4", "1.6x", "2x" = that zoom
        fr["zoom"] = float(m.group(1)); read.append(f"zoom {fr['zoom']}")
    k = 0.5 if re.search(r"\b(slightly|a bit|bit|little|touch)\b", t) else (2.0 if re.search(r"\b(much|lot|way)\b", t) else 1.0)
    for word, key, sgn, step in (("wider", "zoom", -1, "step_zoom"), ("wide", "zoom", -1, "step_zoom"),
                                 ("zoom out", "zoom", -1, "step_zoom"), ("tighter", "zoom", 1, "step_zoom"),
                                 ("closer", "zoom", 1, "step_zoom"), ("zoom in", "zoom", 1, "step_zoom"),
                                 ("lower", "y", 1, "step_pos"), ("down", "y", 1, "step_pos"),
                                 ("higher", "y", -1, "step_pos"), ("up", "y", -1, "step_pos"),
                                 ("left", "x", -1, "step_pos"), ("right", "x", 1, "step_pos")):
        hits = len(re.findall(r"\b" + word + r"\b", t))
        if word == "wide" and re.search(r"\bwider\b", t):
            hits = 0
        if hits:
            fr[key] = fr[key] + sgn * c[step] * k * hits
            read.append(f"{word}" + (f" x{hits}" if hits > 1 else ""))
    if not read:
        if re.search(r"\b(ok|okay|good|yes|fine|approved?|looks good|perfect)\b", t):
            return clamp(fr, c), "ok - proposal kept"
        return clamp(fr, c), "*** answer not understood - proposal kept"
    return clamp(fr, c), ", ".join(read)


# ------------------------------------------------------------------ preview
def font(size):
    from PIL import ImageFont
    for f in ("arialbd.ttf", r"C:\Windows\Fonts\arialbd.ttf", "DejaVuSans-Bold.ttf"):
        try:
            return ImageFont.truetype(f, size)
        except Exception:
            pass
    return ImageFont.load_default()


def proposal(folder):
    try:
        return json.load(open(os.path.join(folder, "_workflow", "zoom-proposal.json"), encoding="utf-8"))
    except Exception:
        return None


def preview(folder, n=1, say=None, title=""):
    """frame + proposal + preview picture. Never touches Resolve. Returns the jpg path (or None)."""
    from PIL import Image, ImageDraw
    c = cfg()
    os.makedirs(OUTD, exist_ok=True)
    wf = os.path.join(folder, "_workflow"); os.makedirs(wf, exist_ok=True)
    tmp = os.path.join(wf, "zoom-frame.jpg")
    clip, t = grab(folder, tmp)
    im = Image.open(tmp).convert("RGB")
    sig = signature(sig_frames(clip, duration(clip)) or [im])
    score, g = best_gym(sig)
    if g and score >= c["gym_match_min"]:
        prop = clamp({"zoom": g["zoom"], "x": g["x"], "y": g["y"]}, c)
        src = f"same gym as {g.get('label', '?')} ({score:.2f} alike) - its approved framing"
    else:
        prop = clamp({"zoom": c["default_zoom"], "x": c["default_x"], "y": c["default_y"]}, c)
        src = "new gym - default framing" + (f" (closest known gym only {score:.2f} alike)" if g else "")
    safe = clamp({"zoom": c["safe_zoom"], "x": c["safe_x"], "y": c["safe_y"]}, c)
    w, h = im.size
    sheet = Image.new("RGB", (1280, 1080), (12, 12, 14))
    top = im.resize((640, 360), Image.LANCZOS)
    d0 = ImageDraw.Draw(top)
    sx = 640 / w
    for fr, col, wd in ((safe, (255, 255, 255), 2), (prop, (112, 213, 73), 5)):
        x0, y0, x1, y1 = [v * sx for v in box(fr, w, h)]
        d0.rectangle([x0, y0, x1, y1], outline=col, width=wd)
    sheet.paste(top, (0, 0))
    big = im.crop(tuple(round(v) for v in box(prop, w, h))).resize((1280, 720), Image.LANCZOS)
    sheet.paste(big, (0, 360))
    dr = ImageDraw.Draw(sheet)
    f1, f2, f3 = font(30), font(22), font(20)
    tx = 660
    dr.text((tx, 16), f"Match {n} framing" + (f" - {title}" if title else ""), fill="white", font=f1)
    dr.text((tx, 62), f"Proposed (green): {describe(prop)}", fill=(112, 213, 73), font=f2)
    dr.text((tx, 92), src, fill=(190, 190, 190), font=f3)
    dr.text((tx, 124), f"White box: the safe framing {describe(safe)}", fill="white", font=f3)
    dr.text((tx, 148), f"(used if there's no reply {c['wait_min']} min after this is sent)", fill=(190, 190, 190), font=f3)
    for k, l in enumerate(["Reply: ok / wider / tighter", "lower = more near court, higher = more above net",
                           "left / right;  'slightly' / 'much' = step size", "no zoom = keep 1x"]):
        dr.text((tx, 196 + k * 34), l, fill="white", font=f3)
    dr.rectangle([0, 360, 520, 398], fill=(0, 0, 0))
    dr.text((10, 366), f"Result: {describe(prop)} (as it will look)", fill=(112, 213, 73), font=f3)
    dr.rectangle([0, 0, 250, 30], fill=(0, 0, 0))
    dr.text((8, 4), "1x as filmed", fill="white", font=f3)
    out = os.path.join(OUTD, f"zoom-check-{n}.jpg")
    sheet.save(out, quality=84)
    json.dump({"proposal": prop, "safe": safe, "source": src, "sig": sig, "clip": os.path.basename(clip), "t": round(t, 1),
               "preview": out, "n": n, "made": time.strftime("%Y-%m-%d %H:%M:%S")},
              open(os.path.join(wf, "zoom-proposal.json"), "w", encoding="utf-8"))
    if say:
        say(f"ZOOM CHECK READY match {n}: {out} - proposed {describe(prop)} ({src})")
    return out


# ------------------------------------------------------------------ decision (just before the export)
def decide(folder, n=1, since=0.0, say=None, label=""):
    """-> (framing dict, log line). Reuses an earlier decision (rebuild / re-export) unless a newer answer came in."""
    c = cfg()
    say = say or (lambda s: None)
    wf = os.path.join(folder, "_workflow"); os.makedirs(wf, exist_ok=True)
    cj = os.path.join(wf, "zoom-choice.json")
    af, kf = ans_file(n), asked_file(n)
    fresh = lambda f: os.path.exists(f) and os.path.getmtime(f) >= since - 5
    if os.path.exists(cj) and not (fresh(af) and os.path.getmtime(af) > os.path.getmtime(cj)):
        j = json.load(open(cj, encoding="utf-8"))
        return clamp(j, c), f"framing: {describe(clamp(j, c))} (decided earlier: {j.get('how', '')})"
    p = proposal(folder)
    if not p:
        try:
            preview(folder, n, say, label)
            p = proposal(folder)
        except Exception as e:
            say(f"*** framing: preview failed ({e!r:.100}) - safe framing")
    prop = clamp(p["proposal"], c) if p else clamp({"zoom": c["safe_zoom"], "x": c["safe_x"], "y": c["safe_y"]}, c)
    safe = clamp({"zoom": c["safe_zoom"], "x": c["safe_x"], "y": c["safe_y"]}, c)
    txt, how = None, ""
    if fresh(af):
        txt = open(af, encoding="utf-8").read()
    elif c["mode"] == "auto":
        fr, how = prop, "auto mode - proposal used"
    elif fresh(kf):
        until = os.path.getmtime(kf) + c["wait_min"] * 60
        if time.time() < until:
            say(f"waiting for the owner's framing answer for match {n} (zoom-answer-{n}.txt) until {time.strftime('%H:%M', time.localtime(until))} …")
        while time.time() < until and not fresh(af):
            time.sleep(5)
        if fresh(af):
            txt = open(af, encoding="utf-8").read()
        else:
            fr, how = safe, f"no reply within {c['wait_min']} min - safe framing"
    else:
        fr, how = safe, "*** the framing preview was never sent - safe framing"
    if txt is not None:
        fr, how = parse(txt, prop, c)
        how = f"the owner: '{txt.strip()[:40]}' -> {how}"
        if p and "not understood" not in how:
            try:
                remember(folder, fr, p.get("sig", []), label)
            except Exception:
                pass
    json.dump(dict(fr, how=how, decided=time.strftime("%Y-%m-%d %H:%M:%S")), open(cj, "w", encoding="utf-8"), indent=1)
    return fr, f"framing: {describe(fr)} ({how})"


def apply_to_choice(choice, folder, n=1, since=0.0, say=None, label=""):
    """picture choice tuple (label, zoom, slope, power, anchor): an explicit zoom (> 1) wins; else the framing is added"""
    lab, z, sl, pw, anchor = choice
    if folder and float(z) <= 1.0 and enabled() and not enabled(folder):
        return choice, "framing: 1x as filmed (iPhone footage)"         # 2026-12-17
    if not enabled(folder) or not folder or float(z) > 1.0:
        return choice, ""
    fr, line = decide(folder, n, since, say, label)
    if fr["zoom"] <= 1.0:
        return choice, line
    return (f"{lab}; {line}", fr["zoom"], sl, pw, anchor_of(fr)), line


def offsets(z, anchor, w=3840, h=2160):
    """Resolve Pan / Tilt (timeline pixels) for zoom z and anchor ('top' / 'bottom' / 'centre' / 'xy:x,y').
    Tilt -(z-1)*h/2 keeps the top edge (as before 2026-12-08); Pan +(z-1)*w/2 keeps the left edge."""
    if str(anchor).startswith("xy:"):
        fx, fy = (float(v) for v in anchor[3:].split(","))
    else:
        fx, fy = 0.5, {"top": 0.0, "bottom": 1.0, "centre": 0.5, "center": 0.5}.get(anchor, 0.0)
    return (1 - 2 * fx) * (z - 1) * w / 2, (2 * fy - 1) * (z - 1) * h / 2


if __name__ == "__main__":
    a = sys.argv[1:]
    if a and a[0] == "preview":
        print(preview(a[1], int(a[2]) if len(a) > 2 else 1, print))
    elif a and a[0] == "parse":
        base = {"zoom": cfg()["default_zoom"], "x": cfg()["default_x"], "y": cfg()["default_y"]}
        fr, how = parse(" ".join(a[1:]), base)
        print(describe(fr), fr, how)
    else:
        print(__doc__)
