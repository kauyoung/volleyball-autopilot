HyperFrames screens used by the match workflow.
  team-intro  + team-final : rendered by hf-bookends.py (make-bookends.py render intro|summary).
  team-wipe                 : rendered by make-set-wipe.py / make-camera-wipe.py (SET n, TIME-OUT, camera gap);
                               wipe.js holds the words; 173 frames = 53 wipe-in + 120 wipe-out.
All three: laid out at 1920x1080, drawn at 4K (#scene zoom 2).
team-intro + team-final (2026-12-24, v3): surface.js + surface.css, keep the two copies identical. A dark card opens
out of the scoreboard's exact place and closes back into it, and the logos travel to and from the board's logo slots.
BAR and SLOT at the top of surface.js repeat the board's size and position from build-scoreboard.lua: change both.
team-wipe (2026-11-12, v2): motion.js + base.css, the 14-degree panel.
Timing that the scripts rely on - do not change without changing them too:
  intro 4.9 s, everything landed by 3.145 s, still frame 3.145-3.195 s (the workflow repeats it for the hold);
  the scoreboard fades in 1.15-1.45 s into the exit (make-bookends.py sb_in), under the closed card;
  FINAL 6.9 s (the workflow holds the last frame); wipe covered on frames 48-125.
match.js / wipe.js are rewritten by the scripts. index.html?p=1 in Chrome = 1080 preview over a stand-in plate.
_renders\ holds the last raw renders (safe to delete). Previous design: _backup-2026-11-12-motion-redo\.
