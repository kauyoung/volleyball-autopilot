"""
2026-11-22 (FIXES-TODO #27, one-shot): J: wasn't plugged in when the last export finished -> wait for it instead of
skipping the archive. Checks every minute for up to 24 h, then starts archive-matches.py J: (copy + verify, never
deletes). Started detached by auto_upload.start_archive(..., wait=True); one line per state in archive-wait-log.txt.

    python archive-when-ready.py [J:]
"""
import os, subprocess, sys, time

W = os.path.dirname(os.path.abspath(__file__))
LOG = os.path.join(W, "archive-wait-log.txt")
drive = (sys.argv[1] if len(sys.argv) > 1 else "J:").rstrip("\\").rstrip(":")


def log(m):
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + m + "\n")


log(f"waiting for {drive}:\\Volleyball Matches (checking every minute, up to 24 h)")
t0 = time.time()
while not os.path.isdir(drive + r":\Volleyball Matches"):
    if time.time() - t0 > 24 * 3600:
        log(f"ARCHIVE NOT STARTED: {drive}: never plugged in within 24 h - run archive-matches.py {drive}: later")
        sys.exit(1)
    time.sleep(60)
time.sleep(20)                                            # let Windows finish mounting the drive
log(f"{drive}: is in after {(time.time() - t0) / 60:.0f} min - archive started (archive-log.txt)")
subprocess.run([sys.executable, os.path.join(W, "archive-matches.py"), drive + ":"], cwd=W,
               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=0x08000000)
log("archive-matches.py finished - see archive-log.txt")
