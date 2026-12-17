"""2026-11-24: the event name for a match, from the parents' web app (your-parents-page.example).

Asks the Apps Script (read only): GET ?eventfor=1&d=<YYYY-MM-DD>&t1=<team 1>&t2=<team 2>&tz=<PC offset>.
It answers from a saved result of that day between those teams (the event name it got when it finished), else
from an event added on the parents' page for that day (or the Timu tournament schedule).

    from event_lookup import lookup
    lookup("2026-12-12", "Home Team", "Ottawa Fusion 14U")
      -> {"ev": "YRV 14U Tournament", "st": "Pool Play", "from": "events"}   or None (nothing found / no internet)

Never raises: a failed lookup just means "no event known" (the run goes on as before).
Command line (for checking by hand): PY event_lookup.py 2026-12-12 "Home Team" "Ottawa Fusion"
"""
import json
import sys
import time
import urllib.parse
import urllib.request

URL = ("https://script.google.com/macros/s/"
       "AKfycbzLYoBWFNaIL78M1C9_0uNXp0vmPjeMXMzGynfOd_PhUabF0MgB2ZuYMM4PtAzXS1N8xg/exec")


def lookup(date, team1, team2="", timeout=15):
    try:
        tz = -int(time.localtime().tm_gmtoff // 60)          # like a phone's getTimezoneOffset(): Toronto = 300
        q = urllib.parse.urlencode({"eventfor": "1", "d": str(date)[:10], "t1": str(team1 or "")[:40],
                                    "t2": str(team2 or "")[:40], "tz": str(tz)})
        with urllib.request.urlopen(URL + "?" + q, timeout=timeout) as r:
            j = json.loads(r.read().decode("utf-8"))
        ev = str(j.get("ev") or "").strip() if j.get("ok") else ""
        if not ev:
            return None
        return {"ev": ev[:80], "st": str(j.get("st") or "").strip()[:30], "from": str(j.get("from") or "")}
    except Exception:
        return None


def full_name(found):
    """"YRV 14U Tournament · Pool Play" (the same "<event> · <stage>" the runs already write), or the event alone."""
    if not found:
        return None
    return found["ev"] + (" · " + found["st"] if found.get("st") else "")


if __name__ == "__main__":
    a = sys.argv[1:]
    if len(a) < 2:
        print(__doc__)
        sys.exit(2)
    f = lookup(a[0], a[1], a[2] if len(a) > 2 else "")
    print(json.dumps(f, ensure_ascii=False) if f else "no event found")
