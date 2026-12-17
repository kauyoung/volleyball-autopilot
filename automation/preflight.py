"""
Pre-flight check (2026-11-22, FIXES-TODO #16). Nov 21: Resolve was closed, then the card was missing - each found
one at a time. This checks everything up front and names ALL that is missing in one line.

    python preflight.py [--tournament] [--no-card]      -> prints, and writes preflight.txt:
        PREFLIGHT OK (warnings: ...)          or
        PREFLIGHT MISSING: <a>; <b>; ...      (+ warnings)

Checked: Resolve running, not started by the Claude app, and (tournament) freshly started (it crashed 16 min into
a 4-hour session on Nov 21 - older than 30 min = warning "restart Resolve"); a camera card (unless --no-card) and
enough space on E: for the card's newest day; the Drive scorekeeper folder; J: for the archive (warning only).
run-match.py / run-tournament.py call check() first and stop with the whole list.
"""
import glob, os, re, shutil, string, subprocess, sys, time

W = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(W, "preflight.txt")
DRIVE_DIR = "F:\\My Drive\\Volleyball Matches \u2013 Scorekeeper"
DEST = "E:\\"
NOWIN = 0x08000000


def _ps(cmd):
    r = subprocess.run(["powershell", "-NoProfile", "-Command", cmd], capture_output=True, text=True, timeout=40,
                       creationflags=NOWIN)
    return r.stdout.strip()


def resolve_info():
    """-> (running, minutes since start or None, parent process name)"""
    out = _ps("$p=Get-CimInstance Win32_Process -Filter \"Name='Resolve.exe'\" | Select -First 1;"
              "if($p){$par=(Get-CimInstance Win32_Process -Filter \"ProcessId=$($p.ParentProcessId)\").Name;"
              "$m=[int]((Get-Date)-$p.CreationDate).TotalMinutes; \"$m|$par\"}")
    if not out:
        return False, None, ""
    m, _, par = out.partition("|")
    try:
        return True, int(m), par.strip().lower()
    except ValueError:
        return True, None, par.strip().lower()


IPHONE_CARD = r"E:\iPhone card\DCIM"     # 2026-12-17: iPhone clips after iphone_ingest.py (see copy-card.find_sources)


def _newest(fs):
    ts = [m.group(1) for f in fs for m in [re.match(r"DJI_(\d{14})", os.path.basename(f))] if m]
    return max(ts) if ts else ""


def card():
    real = None, []
    for L in string.ascii_uppercase:
        if L in "ACE":
            continue
        d = f"{L}:\\DCIM"
        if os.path.isdir(d):
            fs = glob.glob(os.path.join(d, "**", "DJI_*.MP4"), recursive=True)
            if fs:
                real = d, fs
                break
    ifs = glob.glob(os.path.join(IPHONE_CARD, "**", "DJI_*.MP4"), recursive=True)
    if ifs and (not real[0] or _newest(ifs) > _newest(real[1])):
        return IPHONE_CARD, ifs
    return real


def iphone_ingest(say=print):
    """2026-12-17: before looking for a card, bring in new iPhone clips (USB-C or E:\\iPhone inbox) - lossless remux.
    Quick when there is nothing new. Never fatal."""
    try:
        sys.path.insert(0, W)
        import iphone_ingest as _ii
        msg = _ii.run(use_usb=True, since_days=3, say=say)
        if msg:
            say(msg)
    except Exception as e:
        say(f"iPhone check failed ({e!r:.120}) - carrying on")


def check(tournament=False, need_card=True, ingest=False, say=None):
    missing, warn = [], []
    if need_card and ingest:
        iphone_ingest(say or print)
    try:
        run, mins, par = resolve_info()
        if not run:
            missing.append("DaVinci Resolve is not open (open it from the Start menu)")
        elif "claude" in par:
            missing.append("Resolve was started by the Claude app - save, close and reopen it from the Start menu")
        elif tournament and mins is not None and mins > 30:
            warn.append(f"Resolve has been open {mins} min - restart it before a tournament (it crashed 16 min into a long session on Nov 21)")
    except Exception as e:
        warn.append(f"couldn't check Resolve ({e!r:.80})")
    if need_card:
        src, fs = card()
        if not src:
            missing.append("camera footage not found (plug the SD card or the iPhone in; unlock the iPhone)")
        else:
            days = {}
            for f in fs:
                m = re.match(r"DJI_(\d{8})", os.path.basename(f))
                if m:
                    days[m.group(1)] = days.get(m.group(1), 0) + os.path.getsize(f)
            need = days[max(days)] * 1.05 if days else 0
            if src.upper().startswith("E:"):
                need = 0                                  # 2026-12-17: iPhone card is on E: - clips are hard-linked
            try:
                free = shutil.disk_usage(DEST).free
                if free < need:
                    missing.append(f"not enough space on E: ({free / 1e9:.0f} GB free, the card's newest day needs {need / 1e9:.0f} GB)")
            except Exception:
                missing.append("drive E: not found")
    elif not os.path.isdir(DEST):
        missing.append("drive E: not found")
    if not os.path.isdir(DRIVE_DIR):
        missing.append("Google Drive scorekeeper folder missing on F: (start Google Drive for desktop)")
    if not os.path.isdir(r"J:\Volleyball Matches"):
        warn.append("external drive J: not plugged in (needed only for the archive at the end)")
    line = ("PREFLIGHT MISSING: " + "; ".join(missing)) if missing else "PREFLIGHT OK"
    if warn:
        line += "  (warnings: " + "; ".join(warn) + ")"
    try:
        open(OUT, "w", encoding="utf-8").write(time.strftime("%Y-%m-%d %H:%M:%S ") + line + "\n")
    except Exception:
        pass
    return missing, warn, line


EXE = r"C:\Program Files\Blackmagic Design\DaVinci Resolve\Resolve.exe"


def scripting_ok():
    """True when Resolve answers its scripting connection (fully started, Project Manager reachable)"""
    try:
        sys.path.append(r"C:\ProgramData\Blackmagic Design\DaVinci Resolve\Support\Developer\Scripting\Modules")
        os.environ.setdefault("RESOLVE_SCRIPT_LIB", r"C:\Program Files\Blackmagic Design\DaVinci Resolve\fusionscript.dll")
        import DaVinciResolveScript as d
        r = d.scriptapp("Resolve")
        return bool(r and r.GetProjectManager())
    except Exception:
        return False


def start_resolve(say=print, wait_exit=300, wait_up=240):
    """2026-11-22 (FIXES-TODO #28, the owner: Claude MAY start Resolve, never force-close it). Waits for a quitting /
    crashed Resolve.exe to be gone (never kills it), then starts Resolve through Explorer (parent = explorer.exe,
    like the Start menu, so the 'started by the Claude app' guard passes) and waits until scripting answers.
    -> True when Resolve is up and scriptable."""
    t0 = time.time()
    while resolve_info()[0] and not scripting_ok() and time.time() - t0 < wait_exit:
        time.sleep(5)                                     # a crashed / quitting Resolve hangs ~1 min before it exits
    if resolve_info()[0]:
        if scripting_ok():
            return True
        say("Resolve.exe is still there but not answering after %d min - not starting a second one" % (wait_exit // 60))
        return False
    say("starting DaVinci Resolve (through Explorer) ...")
    subprocess.Popen(["explorer.exe", EXE], creationflags=NOWIN)
    t1 = time.time()
    while time.time() - t1 < wait_up:
        time.sleep(5)
        if resolve_info()[0] and scripting_ok():
            time.sleep(20)                                # let it finish loading before the first project call
            say(f"Resolve started and answering ({time.time() - t1:.0f} s)")
            return True
    say(f"Resolve did not come up within {wait_up // 60} min")
    return False


def wait_ready(say=print, tournament=True, need_card=True, alert=None, max_h=6, ingest=False):
    """2026-11-22 (FIXES-TODO #27, one-shot): instead of stopping on a missing item, fix what can be fixed (start
    Resolve) and wait for the rest (card, Drive, E: space), checking every minute. ONE status line + ONE alert when
    something has to wait; another only when the missing list changes. -> (missing, warn, line); missing == [] = go."""
    said, t0 = None, time.time()
    while True:
        mi, wa, ln = check(tournament, need_card, ingest, say)
        if any("not open" in x for x in mi):
            start_resolve(say)
            mi, wa, ln = check(tournament, need_card)
        if not mi:
            if said:
                say("pre-flight: everything is there now - carrying on")
            return mi, wa, ln
        if any("Claude app" in x for x in mi) or time.time() - t0 > max_h * 3600:
            return mi, wa, ln                             # can't fix this one by waiting
        key = "; ".join(mi)
        if key != said:
            said = key
            say("WAITING (checking every minute, the run carries on by itself): " + key)
            if alert:
                try:
                    alert("Volleyball run is waiting", key[:300])
                except Exception:
                    pass
        time.sleep(60)


if __name__ == "__main__":
    mi, wa, ln = check("--tournament" in sys.argv, "--no-card" not in sys.argv)
    print(ln)
    sys.exit(1 if mi else 0)
