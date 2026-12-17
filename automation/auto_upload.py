"""
Auto-upload when nothing is flagged (2026-11-22, the owner: "Yes auto upload if nothing gets flagged").

A match uploads (Unlisted, as always) WITHOUT waiting for upload-approved.txt when ALL of these hold:
  * auto-upload.txt says "on" (write "off" to go back to always asking);
  * the match has no FLAG / *** line (run-summary / tournament flags: timing, camera stops, picture changes ...);
  * its sync-check.txt has finished and every line is OK (no FLAG, no "unclear", not skipped);
  * the owner hasn't said hold: upload-hold.txt written after the run started, "all"/"hold" = every match, "2,3" = those.
The approval kit is still sent to the owner at READY (before the export), so he has the whole export to say "hold".
Anything flagged -> waits for his OK exactly as before.
"""
import os, re

W = os.path.dirname(os.path.abspath(__file__))
SWITCH = os.path.join(W, "auto-upload.txt")
HOLD = os.path.join(W, "upload-hold.txt")


def enabled():
    try:
        return open(SWITCH, encoding="utf-8").read().strip().lower().startswith("on")
    except Exception:
        return False


def held(since, n=None):
    """True when the owner said hold (for match n, or any match when n is None) after the run started"""
    try:
        if os.stat(HOLD).st_mtime < since - 5:      # (os.stat: only "not found" means no hold)
            return False
        txt = open(HOLD, encoding="utf-8", errors="replace").read().strip().lower()
    except FileNotFoundError:
        return False
    except Exception:                                # 2026-12-05 (Codex review): unreadable (locked?) -> treat as held
        return True
    if not txt or re.match(r"(none|release|clear|no hold|off)", txt):   # 2026-12-05: written to lift a hold
        return False
    if re.search(r"\b(all|hold|yes|stop)\b", txt) or not re.findall(r"\d+", txt):
        return True
    if n is None:                                    # 2026-12-05 (Codex review): a single match held by number ("1")
        return True
    return n in {int(x) for x in re.findall(r"\d+", txt)}


def clean(folder, flags):
    """-> ("ok", "") / ("wait", why) / ("no", why)"""
    bad = [f for f in (flags or []) if f and f.strip()]
    if bad:
        return "no", f"{len(bad)} flag(s): {bad[0][:120]}"
    p = os.path.join(folder or "", "sync-check.txt")
    if not os.path.exists(p):
        return "wait", "score-timing check not finished"
    with open(p, encoding="utf-8", errors="replace") as f:
        lines = [l for l in f.read().splitlines() if l.strip()]
    if not lines:
        return "wait", "score-timing check not finished"
    odd = [l for l in lines if l.startswith("FLAG") or "unclear" in l or "skipped" in l or "too few" in l]
    if odd:
        return "no", "score-timing check: " + odd[0][:120]
    if not any(re.search(r"^SYNC CHECK: set \d+ OK\b", l) for l in lines):
        return "no", "score-timing check has no verified set"
    return "ok", ""


# ---------------------------------------------------------------- shared upload gate (2026-11-22 audit B1)
# run-match.py and run-tournament.py used to carry their own copies of these (with slightly different rules).
def approved(raw, numbers, lone_sync_ok_means_all=False):
    """upload-approved.txt text -> the set of approved match numbers.
    'all' / 'ok' / 'yes' anywhere (e.g. 'all sync-ok', 'ok to all') = every match; otherwise the numbers in it
    ('1,3', '1,3 sync-ok'). A single match also takes a lone 'sync-ok' (lone_sync_ok_means_all)."""
    txt = (raw or "").strip().lower()
    words = re.sub(r"sync-ok", " ", txt)
    if re.search(r"\b(all|ok|yes)\b", words) or (lone_sync_ok_means_all and txt == "sync-ok"):
        return set(numbers)
    return {int(x) for x in re.findall(r"\d+", words)} & set(numbers)


def sync_gate(folder, force, since):
    """the score-timing check before an automatic upload: "ok", "wait" or "held: <reason>" """
    if force:
        return "ok"
    p = os.path.join(folder or "", "sync-check.txt")
    if not os.path.exists(p):
        import time
        return "wait" if time.time() - since < 30 * 60 else "held: the score-timing check never finished"
    with open(p, encoding="utf-8", errors="replace") as f:
        txt = f.read()
    if not txt.strip():
        import time
        return "wait" if time.time() - since < 30 * 60 else "held: the score-timing check never finished"
    if "skipped" in txt:
        return "held: the score-timing check was skipped (" + txt.strip().splitlines()[0][12:80] + ")"
    flags = [l for l in txt.splitlines() if l.startswith("FLAG")]
    if flags:
        return "held: " + flags[0][6:140]
    state, reason = clean(folder, [])
    return "ok" if state == "ok" else "held: " + reason


def start_archive(say, py, w, drive="J", wait=False):
    """copy the match folders to the external drive right after the last export (only when <drive>:\\Volleyball Matches
    exists); archive-matches.py copies + verifies, never deletes. ARCHIVE OK in archive-log.txt = safe to format the card."""
    import subprocess
    try:
        if not os.path.isdir(drive + r":\Volleyball Matches"):
            if wait:                                 # 2026-11-22 (one-shot #27): wait for the drive instead of skipping
                subprocess.Popen([py, os.path.join(w, "archive-when-ready.py"), drive + ":"], cwd=w, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=0x00000008 | 0x08000000)
                say(f"archive waits for {drive}: - plug it in any time in the next 24 h and it starts by itself "
                    "(archive-wait-log.txt; ARCHIVE OK in archive-log.txt = safe to format the card)")
                return
            say(f"archive not started - external drive {drive}: not plugged in (run archive-matches.py later)")
            return
        subprocess.Popen([py, os.path.join(w, "archive-matches.py"), drive + ":"], cwd=w, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=0x00000008 | 0x08000000)
        say(f"archive to {drive}: started in the background (archive-log.txt; ARCHIVE OK = safe to format the card)")
    except Exception as e:
        say(f"archive NOT started: {e!r:.200}")
