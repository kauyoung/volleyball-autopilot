#!/usr/bin/env python3
"""Turn scorekeeper events and camera clips into one match video."""

import argparse
from bisect import bisect_right
from contextlib import contextmanager
from dataclasses import dataclass
from fractions import Fraction
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from uuid import uuid4


HERE = Path(__file__).resolve().parent
CLIP_EXTENSIONS = {".mp4", ".mov", ".m4v"}
OUTPUT_MARKER = "Volleyball Scoreboard / make_video.py"
AUDIO_RATE = 48000
FLASH_SECONDS = 0.55  # a new point shows in the team's colour this long
AAC_FRAME = 1024  # allow one packet (21 ms) in the reported length
RATES = tuple(Fraction(rate) for rate in (
    "24000/1001", "24", "25", "30000/1001", "30", "50", "60000/1001", "60"
))
SPORTS_FOLDER = HERE.parent / "resolve-scripts" / "sports"
# Volleyball. The files in resolve-scripts/sports/ override any of these; the
# other settings in those files are for the Resolve scripts only.
DEFAULT_SPORT = {
    "name": "Volleyball", "period_label": "SET", "sets_label": "SETS",
    "show_sets": True, "show_serve": True, "show_point_tags": True, "names_uppercase": True,
    "serve_icon": "", "team1_rgb": (0.439, 0.835, 0.286), "team2_rgb": (0.42, 0.74, 1.0),
    "point_tag_set": "SET POINT", "point_tag_match": "MATCH POINT",
    "use_match_format": True, "sets_to_win": 2, "set_target": 25, "decider_target": 15,
    "decider_from_set": 3, "win_by": 2, "point_cap": 0, "pop_mode": "plus1",
}
HDR_TRANSFERS = {"arib-std-b67", "smpte2084"}


class VideoError(Exception):
    """An error that can be explained without a traceback."""


@contextmanager
def work_directory(parent, prefix=".scoreboard-work-"):
    directory = parent / (prefix + uuid4().hex)
    directory.mkdir()
    try:
        yield directory
    finally:
        shutil.rmtree(directory)


@dataclass(frozen=True)
class Event:
    t: float
    set_no: int
    score1: int
    score2: int
    sets1: int
    sets2: int
    serve: int


@dataclass(frozen=True)
class Match:
    names: tuple[str, str]
    offset: float
    events: list[Event]
    timeouts: list[tuple[float, float | None]]
    sport: dict
    best: bool
    to_win: int
    target: int
    decider: int
    forced_sets: set[int]


def number(value, label):
    try:
        result = float(value)
    except (ValueError, TypeError, OverflowError):
        raise VideoError(f"{label} must be a number.") from None
    if not math.isfinite(result) or isinstance(value, bool):
        raise VideoError(f"{label} must be a finite number.")
    return result


def integer(value, label, minimum=0):
    result = number(value, label)
    if not result.is_integer() or result < minimum:
        raise VideoError(f"{label} must be a whole number of at least {minimum}.")
    return int(result)


def object_value(value, label):
    if not isinstance(value, dict):
        raise VideoError(f"{label} must be a JSON object.")
    return value


def list_value(value, label):
    if not isinstance(value, list):
        raise VideoError(f"{label} must be a JSON list.")
    return value


def read_lua_table(text):
    """Read the flat `return { key = value, ... }` tables in resolve-scripts/sports/."""
    config = {}
    value = r"""("[^"]*"|'[^']*'|\{[^{}]*\}|[^\s,{}"']+)"""
    for line in text.splitlines():
        found = re.match(r"\s*(\w+)\s*=\s*" + value + r"\s*,?\s*(?:--.*)?$", line)
        if not found:
            continue
        key, raw = found.groups()
        if raw in ("true", "false"):
            config[key] = raw == "true"
        elif raw[0] in "\"'":
            config[key] = raw[1:-1]
        elif raw[0] == "{":
            config[key] = [number(part, key) for part in raw[1:-1].split(",") if part.strip()]
        elif raw != "nil":
            config[key] = number(raw, key)
    return config


def sport_settings(choice=None, inline=None):
    """Merge volleyball defaults, a sport name or file, and the match file's own "sport"."""
    config = {}
    if choice:
        path = Path(choice)
        if path.suffix.lower() not in (".lua", ".json"):
            path = SPORTS_FOLDER / f"{choice.lower()}.lua"
        if not path.is_file():
            known = ", ".join(sorted(p.stem for p in SPORTS_FOLDER.glob("*.lua"))) or "none found"
            raise VideoError(f"Unknown sport {choice}. Use one of these ({known}) or a .lua/.json file.")
        try:
            text = path.read_text(encoding="utf-8-sig")
            config = (read_lua_table(text) if path.suffix.lower() == ".lua"
                      else object_value(json.loads(text), "The sport file"))
        except (json.JSONDecodeError, UnicodeError):
            raise VideoError(f"Could not read the sport file {path.name}.") from None
    config = {**config, **(inline or {})}
    sport = dict(DEFAULT_SPORT)
    for key, default in DEFAULT_SPORT.items():
        value = config.get(key)
        if value is None:
            continue
        label = f"Sport setting {key}"
        if key == "serve_icon" and value is False:
            sport["show_serve"] = False
        elif isinstance(default, bool):
            if not isinstance(value, bool):
                raise VideoError(f"{label} must be true or false.")
            sport[key] = value
        elif isinstance(default, int):
            sport[key] = integer(value, label, 0 if key == "point_cap" else 1)
        elif isinstance(default, tuple):
            if not isinstance(value, (list, tuple)) or len(value) != 3:
                raise VideoError(f"{label} must be three numbers from 0 to 1.")
            sport[key] = tuple(min(1, max(0, number(part, label))) for part in value)
        elif not isinstance(value, str):
            raise VideoError(f"{label} must be text.")
        else:
            sport[key] = value
    if sport["pop_mode"] not in ("plus1", "increase", "none"):
        raise VideoError("Sport setting pop_mode must be plus1, increase or none.")
    return sport


def read_match(path, sport_choice=None):
    try:
        data = object_value(json.loads(path.read_text(encoding="utf-8-sig")), "The match")
    except (json.JSONDecodeError, UnicodeError):
        raise VideoError(f"Could not read the match JSON in {path.name}.") from None
    if data.get("version", 1) != 1:
        raise VideoError("This match JSON version is unsupported.")
    events = []
    for i, item in enumerate(list_value(data.get("events"), "events"), 1):
        label = f"Event {i}"
        row = object_value(item, label)
        t = number(row.get("t"), f"{label} time")
        set_no = integer(row.get("set", 1), f"{label} set", 1)
        if t < 0 or (events and (t < events[-1].t or set_no < events[-1].set_no)):
            raise VideoError(f"{label} is out of order or has a negative time.")
        fields = ("score1", "score2", "sets1", "sets2", "serve")
        values = [integer(row.get(key, 0), f"{label} {key}") for key in fields]
        if values[-1] > 2:
            raise VideoError(f"{label} serve must be 0, 1 or 2.")
        if "score1" not in row or "score2" not in row:
            raise VideoError(f"{label} needs both scores.")
        events.append(Event(t, set_no, *values))
    fmt = object_value(data.get("format") or {}, "format")
    inline = data.get("sport")
    sport = sport_settings(sport_choice, inline if isinstance(inline, dict) else None)
    # The phone scorekeeper always writes volleyball targets, so a sport can opt out.
    if not sport["use_match_format"]:
        fmt = {}
    best = fmt.get("mode", "best") == "best"
    to_win = (integer(fmt["sets"], "Number of sets", 1) // 2 + 1 if best and fmt.get("sets")
              else sport["sets_to_win"])
    names = []
    for key, default in (("team1", "Home Team"), ("team2", "Away Team")):
        name = data.get(key) or default
        if not isinstance(name, str):
            raise VideoError(f"{key} must be a team name.")
        name = " ".join(name.split()) or default
        names.append(name.upper() if sport["names_uppercase"] else name)
    timeouts = []
    for item in list_value(data.get("timeouts", []), "timeouts"):
        tap = object_value(item, "Time-out")
        start = number(tap.get("t"), "Time-out time")
        end = None
        if tap.get("wms") is not None and tap.get("endW") is not None:
            end = start + (number(tap["endW"], "Time-out over tap")
                           - number(tap["wms"], "Time-out tap")) / 1000
        timeouts.append((start, end))
    return Match(tuple(names), number(data.get("offset", 0), "Match offset"), events,
                 timeouts, sport, best, to_win,
                 integer(fmt.get("pts") or sport["set_target"], "Set target", 1),
                 integer(fmt.get("decider") or sport["decider_target"], "Deciding-set target", 1),
                 {integer(n, "Forced set", 1)
                  for n in list_value(data.get("forcedSets", []), "forcedSets")})


def scored_points(events):
    """Ignore scoreless events and repeated scores, including the final repeat."""
    result = []
    previous = None
    for event in events:
        scores = (event.set_no, event.score1, event.score2)
        if event.score1 + event.score2 > 0 and scores != previous:
            result.append(event)
        previous = scores
    return result


def parse_time(value):
    parts = value.split(":")
    try:
        if len(parts) == 1:
            seconds = number(value, "Time")
        elif (len(parts) in (2, 3) and all(p.isascii() and p.isdigit() for p in parts[:-1])
              and re.fullmatch(r"[0-9]{1,2}(?:\.[0-9]+)?", parts[-1])):
            seconds = float(parts[-1])
            minutes = int(parts[-2])
            if seconds >= 60 or (len(parts) == 3 and minutes >= 60):
                raise ValueError
            seconds += 60 * minutes + (3600 * int(parts[0]) if len(parts) == 3 else 0)
        else:
            raise ValueError
        if seconds < 0 or not math.isfinite(seconds):
            raise ValueError
    except (ValueError, VideoError, OverflowError):
        raise argparse.ArgumentTypeError("Use MM:SS, H:MM:SS or seconds.") from None
    return seconds


def sync_shift(match, first_point, offset):
    points = scored_points(match.events)
    if not points:
        raise VideoError("There are no scored points in this match.")
    if first_point is not None:
        return first_point - points[0].t - match.offset
    return offset or 0


def point_tags(match, event, final_in_set):
    """The tag for each team. Both have one when a point cap makes the next point decide."""
    sport = match.sport
    scores = (event.score1, event.score2)
    # The phone applies the deciding-set target from set three onward in best mode.
    decider = match.best and event.set_no >= sport["decider_from_set"]
    target = match.decider if decider else match.target
    cap = sport["point_cap"]

    def wins(mine, theirs):
        return mine > theirs and ((mine >= target and mine - theirs >= sport["win_by"])
                                  or (cap and mine >= cap))
    forced = final_in_set and event.set_no in match.forced_sets and scores[0] != scores[1]
    if not sport["show_point_tags"] or not any(scores) or forced or wins(max(scores), min(scores)):
        return ("", "")
    tags = []
    for mine, theirs, won in ((*scores, event.sets1), (*reversed(scores), event.sets2)):
        match_point = match.best and won + 1 >= match.to_win
        tag = sport["point_tag_match" if match_point else "point_tag_set"]
        tags.append(tag if wins(mine + 1, theirs) else "")
    return tuple(tags)


def flash_side(sport, previous, event):
    """The team whose score should flash: 1, 2 or 0 for neither."""
    if sport["pop_mode"] == "none" or previous is None or previous.set_no != event.set_no:
        return 0
    gains = (event.score1 - previous.score1, event.score2 - previous.score2)
    for side, gain in enumerate(gains, 1):
        if gain == 1 or (gain > 1 and sport["pop_mode"] == "increase"):
            return side
    return 0


def state_timeline(match, bias):
    last = {event.set_no: event for event in match.events}
    timeline = []
    previous = None
    flash_until = -math.inf
    flash = 0
    for event in match.events:
        final = last[event.set_no]
        final_score = (event.score1, event.score2) == (final.score1, final.score2)
        t = event.t + bias
        if timeline and flash and flash_until < t:
            timeline.append((flash_until, (*timeline[-1][1][:-1], 0)))
            flash = 0
        new_flash = flash_side(match.sport, previous, event)
        if new_flash:
            flash, flash_until = new_flash, t + FLASH_SECONDS
        elif previous and (previous.set_no, previous.score1, previous.score2) != (
                event.set_no, event.score1, event.score2):
            flash = 0  # a correction or a new set ends the flash
        previous = event
        state = (event.set_no, event.score1, event.score2, event.sets1, event.sets2,
                 event.serve, *point_tags(match, event, final_score), flash)
        if timeline and timeline[-1][0] == t:
            timeline[-1] = (t, state)
        elif not timeline or timeline[-1][1] != state:
            timeline.append((t, state))
    if flash:
        timeline.append((flash_until, (*timeline[-1][1][:-1], 0)))
    return timeline


def plan_cuts(match, points, bias, begin, end, frame_seconds):
    """Return merged half-open cuts in joined-camera time."""
    set_ranges = {}
    for event, t in points:
        set_ranges.setdefault(event.set_no, [t, t])[1] = t
    sets = list(set_ranges.values())
    candidates = [(a[1] + 10, b[0] - 20, 1) for a, b in zip(sets, sets[1:])]
    point_times = [t for _, t in points]
    for tap, over in match.timeouts:
        tap += bias
        index = bisect_right(point_times, tap)
        next_point = point_times[index] if index < len(point_times) else math.inf
        resume = min(tap + 60, next_point - 10) if over is None else over + bias - 3
        candidates.append((tap + 5, resume, 20))
    cuts = []
    for start, stop, minimum in sorted(candidates):
        start, stop = max(begin, start), min(end, stop)
        # Allow a frame of clearance so rounding at a join cannot remove a rally.
        index = bisect_right(point_times, start - frame_seconds)
        if index < len(point_times):
            stop = min(stop, point_times[index] - frame_seconds)
        if stop - start + 1e-9 < minimum:
            continue
        if cuts and start <= cuts[-1][1]:
            cuts[-1] = (cuts[-1][0], max(stop, cuts[-1][1]))
        else:
            cuts.append((start, stop))
    return cuts


def kept_ranges(begin, end, cuts):
    for start, stop in cuts:
        if start > begin:
            yield begin, start
        begin = stop
    if end > begin:
        yield begin, end


def natural_key(path):
    parts = re.split(r"([0-9]+)", path.name.casefold())
    return tuple(int(p) if i % 2 else p for i, p in enumerate(parts)), path.name


def discover_inputs(args):
    if args.folder:
        if args.match is not None or args.clips is not None:
            raise VideoError("Use a match folder or use --match and --clips together.")
        files = sorted((p for p in args.folder.iterdir() if p.is_file()
                        and not p.name.startswith("._")), key=natural_key)
        matches = [p for p in files if p.suffix.lower() == ".json"]
        if len(matches) != 1:
            found = ", ".join(p.name for p in matches) or "none"
            raise VideoError(f"Expected one match JSON in the folder. Found {found}.")
        clips = [p for p in files if p.suffix.lower() in CLIP_EXTENSIONS]
        return matches[0].resolve(), [p.resolve() for p in clips]
    if args.match is None or args.clips is None:
        raise VideoError("Give a match folder or use --match FILE --clips A B C.")
    return args.match.resolve(), [p.resolve() for p in args.clips]


def command(args, *, stdout=subprocess.PIPE):
    try:
        result = subprocess.run(args, stdout=stdout, stderr=subprocess.PIPE, check=False)
    except FileNotFoundError:
        raise VideoError(f"{args[0]} was not found. Install FFmpeg and add it to PATH.") from None
    if result.returncode:
        tool_failure(args[0], result.stderr)
    return result


def tool_failure(tool, output):
    useful = "\n".join(output.decode("utf-8", errors="replace").strip().splitlines()[-12:])
    raise VideoError(f"{tool} could not finish.\n{useful}")


def probe(path):
    result = command(["ffprobe", "-v", "error", "-show_streams", "-show_format",
                      "-of", "json", str(path)])
    return json.loads(result.stdout)


def fraction(value):
    try:
        return Fraction(str(value).replace(":", "/"))
    except (ValueError, ZeroDivisionError):
        return Fraction()


def nearest_rate(value):
    rate = fraction(value)
    if rate <= 0:
        raise VideoError("Could not determine the first clip's frame rate.")
    if Fraction("59.9") <= rate < 60:
        return Fraction(60000, 1001)
    return min(RATES, key=lambda option: abs(option - rate))


@dataclass(frozen=True)
class Clip:
    path: Path
    video: int
    audio: int | None
    seek_base: float
    duration: float
    display_width: Fraction
    display_height: Fraction
    rate: Fraction
    transfer: str
    primaries: str
    matrix: str


def read_clip(path, skip_outputs):
    data = probe(path)
    container = data.get("format", {})
    if skip_outputs and container.get("tags", {}).get("comment") == OUTPUT_MARKER:
        return None
    streams = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"
                  and not s.get("disposition", {}).get("attached_pic")), None)
    if not video:
        raise VideoError(f"No video stream in {path.name}.")
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    base = fraction(container.get("start_time"))
    video_start = fraction(video.get("start_time", base))
    duration = (fraction(video.get("duration_ts")) * fraction(video.get("time_base"))
                or fraction(video.get("duration"))
                or fraction(container.get("duration")) - (video_start - base))
    width, height = video.get("width", 0), video.get("height", 0)
    if duration <= 0 or width <= 0 or height <= 0:
        raise VideoError(f"Could not read the video size or duration in {path.name}.")
    sar = fraction(video.get("sample_aspect_ratio")) or Fraction(1)
    rotation = next((s["rotation"] for s in video.get("side_data_list", [])
                     if "rotation" in s), video.get("tags", {}).get("rotate", 0))
    display_width, display_height = width * sar, Fraction(height)
    if round(float(rotation) / 90) % 2:
        display_width, display_height = display_height, display_width
    rate = fraction(video.get("avg_frame_rate")) or fraction(video.get("r_frame_rate"))
    return Clip(path, video["index"], audio["index"] if audio else None,
                float(video_start - base), float(duration), display_width, display_height,
                rate, video.get("color_transfer", ""), video.get("color_primaries", ""),
                video.get("color_space", ""))


def even(value):
    return max(2, 2 * round(value / 2))


@dataclass(frozen=True)
class Picture:
    width: int
    height: int
    rate: Fraction
    transfer: str
    primaries: str
    matrix: str

    @property
    def hdr(self):
        return self.transfer in HDR_TRANSFERS

    @property
    def pixels(self):
        return "yuv420p10le" if self.hdr else "yuv420p"

    @property
    def swscale_matrix(self):
        return "bt2020" if self.hdr and self.matrix.startswith("bt2020") else self.matrix

    def tags(self):
        return ["-color_range", "tv", "-colorspace", self.matrix,
                "-color_primaries", self.primaries, "-color_trc", self.transfer]

    def frame_tags(self):
        return (f"setparams=range=limited:colorspace={self.matrix}:"
                f"color_primaries={self.primaries}:color_trc={self.transfer}")


def picture_for(clips, height):
    first = clips[0]
    transfers = {c.transfer if c.transfer in HDR_TRANSFERS else "SDR" for c in clips}
    if len(transfers) > 1:
        raise VideoError("The clips mix SDR and HDR or mix HLG and PQ. Use clips with the same colour format.")
    if first.display_width < first.display_height:
        print("Warning: the first clip is portrait. The output will be portrait.")
    if any((c.display_width, c.display_height) != (first.display_width, first.display_height)
           for c in clips[1:]):
        print("The clips have different display sizes. Fitting them into the first clip's shape with padding.")
    height = even(min(height, first.display_height) if height else first.display_height)
    width = even(height * first.display_width / first.display_height)
    if first.transfer in HDR_TRANSFERS:
        primaries = first.primaries if first.primaries not in ("", "unknown", "reserved") else "bt2020"
        matrix = first.matrix if first.matrix in ("bt2020nc", "bt2020c", "bt709") else "bt2020nc"
        return Picture(width, height, nearest_rate(first.rate), first.transfer, primaries, matrix)
    return Picture(width, height, nearest_rate(first.rate), "bt709", "bt709", "bt709")


def rounded(value):
    return math.floor(value + Fraction(1, 2))


@dataclass(frozen=True)
class Piece:
    clip: Clip
    start: float
    joined_start: float
    joined_end: float
    output_start: float
    first_frame: int
    end_frame: int

    @property
    def frames(self):
        return self.end_frame - self.first_frame


def plan_pieces(clips, ranges, rate):
    pieces = []
    start_of_clip = 0.0
    output_time = 0.0
    for clip in clips:
        end_of_clip = start_of_clip + clip.duration
        for start, end in ranges:
            a, b = max(start, start_of_clip), min(end, end_of_clip)
            if b <= a:
                continue
            first = rounded(output_time * rate)
            end_frame = rounded((output_time + b - a) * rate)
            if end_frame > first:
                pieces.append(Piece(clip, a - start_of_clip, a, b, output_time, first, end_frame))
            output_time += b - a
        start_of_clip = end_of_clip
    return pieces


def piece_states(piece, timeline, times, rate, final_piece=False):
    first_time = piece.joined_start + max(0, float(piece.first_frame / rate) - piece.output_start)
    index = bisect_right(times, first_time + 1e-9)
    initial = timeline[index - 1][1] if index else (1, 0, 0, 0, 0, 0, "", "", 0)
    changes = [(0, initial)]
    for i in range(index, len(timeline)):
        t, state = timeline[i]
        if t >= piece.joined_end:
            break
        frame = math.ceil((piece.output_start + t - piece.joined_start) * rate - 1e-7)
        local = max(0, frame - piece.first_frame)
        if local >= piece.frames:
            if not final_piece:
                break
            # A tap can land after the last frame's timestamp but before EOF.
            local = piece.frames - 1
        if local == changes[-1][0]:
            changes[-1] = (local, state)
        elif state != changes[-1][1]:
            changes.append((local, state))
    return changes


def concat_quote(path):
    # FFconcat uses single quotes; a literal apostrophe is escaped outside them.
    name = path.as_posix() if isinstance(path, Path) else path
    return "'" + name.replace("'", "'\\''") + "'"


def seconds(value):
    return f"{float(value):.6f}"


def write_concat(path, entries, rate, image_list=False):
    """Emit durations from absolute frame boundaries to avoid cumulative rounding."""
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write("ffconcat version 1.0\n")
        for name, first, end in entries:
            duration_us = rounded(Fraction(end * 1_000_000, 1) / rate) - rounded(
                Fraction(first * 1_000_000, 1) / rate)
            handle.write(f"file {concat_quote(name)}\n")
            if image_list:
                handle.write(f"option framerate {rate}\n")
            handle.write(f"duration {seconds(Fraction(duration_us, 1_000_000))}\n")


class Boards:
    """Draw and cache a small transparent PNG for each scoreboard state."""

    def __init__(self, picture, names, logos, work, sport):
        try:
            from PIL import Image, ImageDraw, ImageFont
        except ImportError:
            raise VideoError("Pillow is missing. On a Mac run: brew install pillow. "
                             "On Windows run: python -m pip install Pillow. See README.md for more.") from None
        self.Image, self.Draw, self.Font = Image, ImageDraw.Draw, ImageFont.truetype
        self.names, self.work, self.sport = names, work, sport
        self.files, self.fonts = {}, {}
        self.width = even(min(picture.height * 1.20, picture.width * .95))
        self.unit = min(picture.height / 1080, self.width / 940) * 3
        self.height = even(math.ceil(116 * self.unit / 3))
        self.x = max(0, 2 * ((picture.width - self.width) // 4))
        self.y = max(0, 2 * (round((picture.height * .90 - self.height) / 2)))
        self.signal = {"arib-std-b67": .75, "smpte2084": .58}.get(picture.transfer, 1)
        self.logos = [self.load_icon(p, 57) if p else None for p in logos]
        if sport["serve_icon"]:
            self.ball = self.load_icon(Path(sport["serve_icon"]), 30)
        else:
            icon = HERE.parent / "assets" / "volleyball-serve-icon-bold.png"
            self.ball = self.load_icon(icon, 30) if icon.is_file() else None

    def load_icon(self, path, size):
        try:
            with self.Image.open(path) as source:
                if source.format != "PNG":
                    raise VideoError(f"{path.name} must be a PNG image.")
                icon = source.convert("RGBA")
        except OSError:
            raise VideoError(f"Could not open PNG image {path.name}.") from None
        bounds = icon.getbbox()
        if bounds:
            icon = icon.crop(bounds)
        limit = max(1, round(size * self.unit))
        icon.thumbnail((limit, limit), self.Image.Resampling.LANCZOS)
        return icon

    def font(self, size, bold):
        pixels = max(1, round(size * self.unit))
        key = (pixels, bold)
        if key not in self.fonts:
            weight = "Bold" if bold else "SemiBold"
            self.fonts[key] = self.Font(str(HERE / "fonts" / f"BarlowCondensed-{weight}.ttf"), pixels)
        return self.fonts[key]

    def label(self, draw, text, x, y, size, *, ink="white", align="center",
              width=None, minimum=18, bold=False):
        font = self.font(size, bold)
        if width is not None:
            while font.getlength(text) > width and size > minimum:
                size -= 1
                font = self.font(size, bold)
            if font.getlength(text) > width:
                if font.getlength("…") > width:
                    return
                # Find the longest prefix with room for the ellipsis.
                low, high = 0, len(text)
                while low < high:
                    mid = (low + high + 1) // 2
                    if font.getlength(text[:mid] + "…") <= width:
                        low = mid
                    else:
                        high = mid - 1
                text = text[:low].rstrip() + "…"
        left, top, right, bottom = font.getbbox(text)
        start = {"left": x - left, "right": x - right, "center": x - (left + right) / 2}[align]
        draw.text((start, y - (top + bottom) / 2), text, fill=ink, font=font)

    def png(self, state):
        if state in self.files:
            return self.files[state]
        name = f"board-{len(self.files):04d}.png"
        self.draw(state).save(self.work / name, compress_level=2)
        self.files[state] = name
        return name

    def draw(self, state):
        set_no, score1, score2, sets1, sets2, serve, *tags, flash = state
        sport = self.sport
        w, h = self.width * 3, self.height * 3
        u = self.unit
        image = self.Image.new("RGBA", (w, h))
        draw = self.Draw(image)
        colours = [tuple(round(part * 255) for part in sport[key]) for key in ("team1_rgb", "team2_rgb")]
        dark, centre, outline = (2, 3, 3, 189), (42, 42, 42, 197), (155, 155, 155, 95)
        bar_top, bottom, mid = h - 80*u, h - 2*u, h - 41*u
        tab_top = bar_top - 34*u
        x1, x2, xc, x3, x4 = (w * f for f in (.362, .424, .5, .576, .638))
        line = max(1, round(u))
        draw.rounded_rectangle((u, bar_top, w-u, bottom), 19*u, dark, outline, line)
        draw.rounded_rectangle((x2, tab_top, x3, bar_top+9*u), 5*u, centre, outline, line)
        draw.rectangle((x2, bar_top, x3, bottom), centre, outline, line)
        draw.rectangle((x2+line, bar_top-line, x3-line, bar_top+line), centre)
        if not sport["show_sets"]:
            x1, x4 = x2, x3  # the names get the room of the hidden cells
        for x in (x1, x4) if sport["show_sets"] else ():
            draw.line((x, bar_top, x, bottom), fill=outline, width=line)
        draw.line((xc, bar_top+14*u, xc, bottom-14*u), fill=(205, 205, 205, 147), width=line)
        self.label(draw, f"{' '.join(sport['period_label'])}   {set_no}", xc, tab_top+16*u, 20,
                   width=x3-x2-6*u, minimum=12, bold=True)
        for value, x in ((sets1, (x1+x2)/2), (sets2, (x3+x4)/2)) if sport["show_sets"] else ():
            self.label(draw, " ".join(sport["sets_label"]), x, mid-15*u, 15, width=x2-x1-4*u, minimum=9, bold=True)
            self.label(draw, str(value), x, mid+12*u, 32, width=x2-x1-4*u, minimum=14)
        for i, (value, x) in enumerate(((score1, (x2+xc)/2), (score2, (xc+x3)/2)), 1):
            self.label(draw, str(value), x, mid+2*u, 58, width=xc-x2-6*u, minimum=20, bold=True,
                       ink=colours[i-1] if flash == i else "white")
        for i, colour in enumerate(colours, 1):
            left = i == 1
            edge, divider, direction = (0, x1, 1) if left else (w, x4, -1)
            accent = edge + direction*10*u
            draw.rounded_rectangle((accent-1.5*u, mid-24*u, accent+1.5*u, mid+24*u), u, colour)
            start, finish = edge + direction*28*u, divider - direction*14*u
            logo = self.logos[i-1]
            if logo:
                logo_x = start if left else start - logo.width
                image.alpha_composite(logo, (round(logo_x), round(mid-logo.height/2)))
                start += direction*(logo.width + 8*u)
            if serve == i and sport["show_serve"]:
                x = finish - direction*9*u
                if self.ball:
                    image.alpha_composite(self.ball, (round(x-self.ball.width/2),
                                                     round(mid-self.ball.height/2)))
                else:
                    draw.ellipse((x-4*u, mid-4*u, x+4*u, mid+4*u), fill=colour)
                finish -= direction*32*u
            self.label(draw, self.names[i-1], start, mid, 34, width=direction*(finish-start),
                       align="left" if left else "right", bold=True)
            if tags[i-1]:
                a = 21*u if left else w-211*u
                b = 211*u if left else w-21*u
                draw.rounded_rectangle((a, tab_top, b, bar_top-5*u), 8*u, dark)
                self.label(draw, tags[i-1], (a+b)/2, tab_top+14*u, 22, ink=colour,
                           width=b-a-12*u, minimum=12, bold=True)
        if self.signal != 1:
            red, green_layer, blue_layer, alpha = image.split()
            dim = [round(i * self.signal) for i in range(256)]
            image = self.Image.merge("RGBA", (red.point(dim), green_layer.point(dim),
                                              blue_layer.point(dim), alpha))
        return image.resize((self.width, self.height), self.Image.Resampling.LANCZOS)


FFMPEG = ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error"]


def check_filters(preview, hdr):
    output = command(["ffmpeg", "-hide_banner", "-filters"]).stdout.decode(errors="replace")
    available = set(re.findall(r"^\s*[.A-Z]+\s+(\w+)\s+", output, flags=re.MULTILINE))
    required = {"fps", "setpts", "scale", "pad", "setsar", "setparams", "format", "tpad", "overlay"}
    if hdr:
        required.add("sidedata")
    if not preview:
        required.update({"aresample", "apad", "atrim", "asetpts", "afade", "loudnorm", "color"})
    missing = sorted(required - available)
    if missing:
        raise VideoError(f"This FFmpeg is missing filters: {', '.join(missing)}. Install a full FFmpeg build.")


def choose_encoder(picture, mode, work):
    if picture.hdr:
        cpu = ("libx265", ["-preset", "fast", "-crf", "20",
                         "-x265-params", "pools=4:frame-threads=2:log-level=error"])
        codec, quality = "hevc", "20"
    else:
        cpu = ("libx264", ["-preset", "fast", "-crf", "18"])
        codec, quality = "h264", "18"
    bitrate = max(2, round(12 * (picture.width * picture.height / (1920 * 1080))
                           * math.sqrt(float(picture.rate) / 30) * (.75 if picture.hdr else 1)))
    if sys.platform == "darwin":
        hardware = [(f"{codec}_videotoolbox", ["-allow_sw", "0", "-b:v", f"{bitrate}M"])]
    else:
        hardware = [(f"{codec}_nvenc", ["-preset", "p5", "-rc", "vbr", "-cq", quality, "-b:v", "0"]),
                    (f"{codec}_qsv", ["-global_quality", quality])]
        if sys.platform == "win32":
            hardware.append((f"{codec}_amf", ["-quality", "quality", "-b:v", f"{bitrate}M"]))
    candidates = hardware + [cpu] if mode == "auto" else [cpu]
    errors = b""
    for encoder, options in candidates:
        args = ["-c:v", encoder, "-threads:v", "4", "-bf", "0", *options]
        # Some hardware encoders need an NV12/P010 input instead of planar YUV.
        pix_fmt = {"hevc_qsv": "p010le", "h264_qsv": "nv12",
                   "hevc_amf": "p010le", "h264_amf": "nv12"}.get(encoder, picture.pixels)
        args += ["-pix_fmt", pix_fmt, *picture.tags()]
        sample = work / "encoder-test.mp4"
        result = subprocess.run(
            [*FFMPEG, "-filter_threads", "2", "-f", "lavfi", "-i",
             f"color=s={picture.width}x{picture.height}:r={picture.rate},format={picture.pixels},"
             f"{picture.frame_tags()}",
             "-frames:v", "4", *args, "-y", str(sample)],
            capture_output=True, check=False,
        )
        if result.returncode == 0:
            test = probe(sample)["streams"][0]
            if test.get("pix_fmt") == picture.pixels and test.get("nb_frames") == "4":
                print(f"Encoder: {encoder}")
                return args
            errors = b"The encoder test did not produce four frames in the required pixel format."
        else:
            errors = result.stderr
    tool_failure("FFmpeg encoder test", errors)


def fitted_size(clip, picture):
    factor = min(picture.width / clip.display_width, picture.height / clip.display_height)
    return even(clip.display_width * factor), even(clip.display_height * factor)


def video_args(clip, start, picture, boards, overlay_input):
    # Seek near the cut, then keep a little preroll so fps can select a frame
    # even when the cut lands just after the final VFR frame's timestamp.
    seek = max(0.0, clip.seek_base + start - 1)
    preroll = clip.seek_base + start - seek
    width, height = fitted_size(clip, picture)
    overlay_format = "yuv420p10" if picture.hdr else "yuv420"
    alpha_format = "yuva420p10le" if picture.hdr else "yuva420p"
    matrix = picture.swscale_matrix
    # The composited frames retain the HDR base layer. Discard the camera's
    # per-frame Dolby Vision instructions, which describe the original pixels.
    dolby = ("sidedata=mode=delete:type=DOVI_RPU_BUFFER,"
             "sidedata=mode=delete:type=DOVI_METADATA," if picture.hdr else "")
    filters = (
        f"[0:{clip.video}]fps=fps={picture.rate}:start_time={seconds(preroll)}:eof_action=pass,"
        f"setpts=PTS-STARTPTS,{dolby}scale={width}:{height}:out_color_matrix={matrix}:out_range=tv,"
        f"format={picture.pixels},setsar=1,pad={picture.width}:{picture.height}:"
        f"(ow-iw)/2:(oh-ih)/2,tpad=stop_mode=clone:stop=-1[video];"
        f"[1:v]scale=out_color_matrix={matrix}:out_range=tv,format={alpha_format}[board];"
        f"[video][board]overlay=x={boards.x}:y={boards.y}:format={overlay_format},{picture.frame_tags()}"
    )
    return ["-filter_complex_threads", "2", "-threads", "4", "-ss", seconds(seek),
            "-i", str(clip.path), *overlay_input], filters


def progress_encode(args, work, duration):
    log = work / "ffmpeg.log"
    last_print = time.monotonic()
    with log.open("wb") as errors, subprocess.Popen(
        [*FFMPEG, "-progress", "pipe:1", *args], stdout=subprocess.PIPE, stderr=errors,
        text=True, encoding="ascii", errors="replace",
    ) as process:
        try:
            for line in process.stdout:
                if line.startswith("out_time_us=") and time.monotonic() - last_print >= 10:
                    value = line.partition("=")[2].strip()
                    if value.lstrip("-").isdigit():
                        done = int(value) / 1_000_000
                        print(f"  {min(100, max(0, 100 * done / duration)):.0f}% of this piece", flush=True)
                        last_print = time.monotonic()
            status = process.wait()
        except KeyboardInterrupt:
            process.kill()
            raise
    if status:
        with log.open("rb") as handle:
            handle.seek(max(0, log.stat().st_size - 8192))
            tool_failure("FFmpeg video encode", handle.read())


def encode_piece(piece, changes, picture, boards, encoder, work, filename):
    names = [(boards.png(state), frame) for frame, state in changes]
    ends = [frame for _, frame in names[1:]] + [piece.frames]
    board_list = work / "boards.ffconcat"
    write_concat(board_list, [(name, frame, end) for (name, frame), end in zip(names, ends)],
                 picture.rate, image_list=True)
    local_start = max(0, piece.start + float(piece.first_frame / picture.rate) - piece.output_start)
    args, filters = video_args(piece.clip, local_start, picture, boards,
                               ["-f", "concat", "-safe", "0", "-i", str(board_list)])
    progress_encode([
        *args, "-filter_complex", filters + "[out]", "-map", "[out]",
        "-map_metadata", "-1", "-map_chapters", "-1", "-an", "-frames:v", str(piece.frames),
        "-fps_mode", "passthrough",
        "-enc_time_base", f"{picture.rate.denominator}/{picture.rate.numerator}",
        "-video_track_timescale", str(picture.rate.numerator),
        *encoder, "-y", str(work / filename),
    ], work, float(piece.frames / picture.rate))
    track = probe(work / filename)["streams"][0]
    if int(track.get("nb_frames", 0)) != piece.frames:
        raise VideoError(f"Could not get all {piece.frames} frames for a piece of {piece.clip.path.name}.")


def sample_at(frame, rate):
    return rounded(Fraction(frame * AUDIO_RATE, 1) / rate)


def append_audio(piece, rate, pcm):
    count = sample_at(piece.end_frame, rate) - sample_at(piece.first_frame, rate)
    fade = min(round(.030 * AUDIO_RATE), count // 2)
    clip = piece.clip
    before = pcm.stat().st_size if pcm.exists() else 0
    with pcm.open("ab") as handle:
        if clip.audio is not None:
            seek = max(0, clip.seek_base + piece.start)
            filters = (f"aresample={AUDIO_RATE}:async=1:first_pts=0,"
                       f"apad=whole_len={count},atrim=end_sample={count}")
            if fade:
                filters += (f",afade=t=in:ss=0:ns={fade},"
                            f"afade=t=out:ss={count-fade}:ns={fade}")
            command([*FFMPEG, "-ss", seconds(seek), "-i", str(clip.path),
                     "-map", f"0:{clip.audio}", "-af", filters, "-ac", "2",
                     "-ar", str(AUDIO_RATE), "-c:a", "pcm_s16le", "-f", "s16le", "pipe:1"],
                    stdout=handle)
    missing = before + count * 4 - pcm.stat().st_size
    if missing < 0:
        raise VideoError("The decoded audio was longer than planned.")
    # Audio can be absent entirely, including an edit beyond the audio track's end.
    if missing:
        zeroes = bytes(min(missing, 256 * 1024))
        with pcm.open("ab") as handle:
            while missing:
                size = min(missing, len(zeroes))
                handle.write(zeroes[:size])
                missing -= size


def audio_input(pcm):
    return ["-f", "s16le", "-ar", str(AUDIO_RATE), "-ac", "2", "-i", str(pcm)]


def measure_audio(pcm):
    print("Measuring audio loudness…", flush=True)
    target = "loudnorm=I=-14:TP=-1.5:LRA=11"
    result = command(["ffmpeg", "-hide_banner", "-nostdin", "-nostats", "-loglevel", "info",
                      *audio_input(pcm), "-af", target + ":print_format=json", "-f", "null", "-"])
    log = result.stderr.decode(errors="replace")
    match = re.search(r'\{\s*"input_i".*?\}', log, re.DOTALL)
    if not match:
        raise VideoError("FFmpeg did not report an audio loudness measurement.")
    stats = json.loads(match.group())
    keys = {"input_i": "measured_I", "input_tp": "measured_TP", "input_lra": "measured_LRA",
            "input_thresh": "measured_thresh", "target_offset": "offset"}
    if any(not math.isfinite(float(stats[key])) for key in keys):
        print("Audio is silent or below the loudness meter's threshold. Keeping its level.")
        return None
    return target + ":linear=true:" + ":".join(f"{option}={stats[key]}" for key, option in keys.items())


def finish_audio(loudnorm, count):
    # loudnorm outputs 100 ms blocks whose timestamps can overstate the trimmed
    # length in the MP4, so number the samples afresh after trimming.
    chain = f"aresample={AUDIO_RATE},apad=whole_len={count},atrim=end_sample={count},asetpts=N/SR/TB"
    return loudnorm + "," + chain if loudnorm else chain


def mux_video(list_path, pcm, output, picture, frames):
    loudnorm = measure_audio(pcm)
    count = sample_at(frames, picture.rate)
    audio_filter = finish_audio(loudnorm, count)
    print("Joining video and finishing audio…", flush=True)
    args = [*FFMPEG, "-f", "concat", "-safe", "0", "-i", str(list_path), *audio_input(pcm),
            "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-af", audio_filter,
            "-c:a", "aac", "-ar", str(AUDIO_RATE), "-ac", "2", "-b:a", "192k",
            "-video_track_timescale", str(picture.rate.numerator),
            "-movie_timescale", str(AUDIO_RATE), "-map_metadata", "-1",
            "-metadata", f"comment={OUTPUT_MARKER}", *picture.tags(), "-movflags", "+faststart+write_colr"]
    if picture.hdr:
        args += ["-tag:v", "hvc1"]
    command([*args, "-y", str(output)])
    data = probe(output)
    streams = data["streams"]
    expected = Fraction(frames, 1) / picture.rate
    if len(streams) != 2:
        raise VideoError("The finished file is missing a video or audio track.")
    video, audio = streams
    video_length = fraction(video.get("duration_ts")) * fraction(video.get("time_base"))
    audio_length = fraction(audio.get("duration_ts")) * fraction(audio.get("time_base"))
    if (video.get("codec_type") != "video" or int(video.get("nb_frames", 0)) != frames
            or video_length != expected or fraction(video.get("avg_frame_rate")) != picture.rate):
        raise VideoError("The finished video frame count, frame rate or length differs from the plan.")
    if (audio.get("codec_name") != "aac" or int(audio.get("sample_rate", 0)) != AUDIO_RATE
            or audio.get("channels") != 2
            or abs(audio_length * AUDIO_RATE - count) > AAC_FRAME):
        raise VideoError("The finished audio format or length differs from the plan.")
    if abs(fraction(data["format"].get("duration")) - expected) > Fraction(AAC_FRAME + 1, AUDIO_RATE):
        raise VideoError("The finished MP4 duration differs from the plan.")
    expected_tags = (picture.pixels, picture.transfer, picture.primaries, picture.matrix)
    tags = tuple(video.get(key) for key in ("pix_fmt", "color_transfer", "color_primaries", "color_space"))
    if tags != expected_tags:
        raise VideoError(f"The finished video lost its expected pixel format or colour tags "
                         f"(expected {expected_tags}, found {tags}).")
    print(f"Verified {frames:,} frames, {float(expected):.3f} s of video and "
          f"{float(audio_length):.3f} s of stereo audio.")


def available_name(path):
    candidate = path
    index = 2
    while os.path.lexists(candidate):
        candidate = path.with_name(f"{path.stem} ({index}){path.suffix}")
        index += 1
    return candidate


def publish(source, wanted):
    """Publish a completed file without replacing another run's output."""
    while True:
        dest = available_name(wanted)
        try:
            if os.name == "nt":
                source.rename(dest)  # Windows rename refuses an existing destination.
            else:
                os.link(source, dest)
        except FileExistsError:
            continue
        except OSError:
            if os.name == "nt":
                raise
            # Some removable filesystems lack hard links. Reserve the name first.
            try:
                reservation = dest.open("xb")
            except FileExistsError:
                continue
            try:
                reservation.close()
                source.replace(dest)
            except BaseException:
                dest.unlink(missing_ok=True)
                raise
        return dest


def preview_frames(points, pieces, timeline, times, picture, boards, output, work):
    indices = dict.fromkeys((0, len(points) // 2, len(points) - 1))
    for number_, index in enumerate(indices, 1):
        _, t = points[index]
        piece = next((p for p in reversed(pieces) if p.joined_start <= t + 1e-9), pieces[0])
        frame = math.ceil((piece.output_start + t - piece.joined_start) * picture.rate - 1e-7)
        frame = max(piece.first_frame, min(frame, piece.end_frame - 1))
        changes = piece_states(piece, timeline, times, picture.rate, final_piece=piece is pieces[-1])
        state = changes[bisect_right([f for f, _ in changes], frame-piece.first_frame)-1][1]
        start = max(0, piece.start + float(frame / picture.rate) - piece.output_start)
        camera_t = piece.joined_start + start - piece.start
        args, filters = video_args(piece.clip, start, picture, boards,
                                   ["-i", str(work / boards.png(state))])
        still = work / "preview.png"
        filters += f",scale=in_color_matrix={picture.swscale_matrix}:in_range=tv:out_range=pc,format=rgb24[out]"
        command([*FFMPEG, *args, "-filter_complex", filters, "-map", "[out]", "-an",
                 "-frames:v", "1", "-update", "1", "-y", str(still)])
        if not still.is_file():
            raise VideoError(f"No preview frame could be read near {camera_t:.3f} s.")
        name = output.with_name(f"{output.stem} - preview {number_}.png")
        dest = publish(still, name)
        print(f"Preview at {camera_t:.3f} s in the joined clips → {dest.name}")


def check_disk(folder, picture, duration, preview):
    # Allow for both the video pieces and the final file during faststart muxing.
    bits_per_pixel = .16 if picture.hdr else .20
    video_bytes = duration * picture.width * picture.height * float(picture.rate) * bits_per_pixel / 8
    estimate = (picture.width * picture.height * 12 if preview else
                2 * video_bytes + duration * (AUDIO_RATE * 4 + 24_000))
    needed = 32 * 1024**2 + estimate
    if shutil.disk_usage(folder).free < needed:
        raise VideoError(f"Free up about {needed / 1024**3:.1f} GiB beside the output, or choose another drive with -o.")


def render(pieces, points, match, bias, picture, output, args):
    check_filters(args.preview, picture.hdr)
    frames = pieces[-1].end_frame
    check_disk(output.parent, picture, float(frames / picture.rate), args.preview)
    timeline = state_timeline(match, bias)
    times = [t for t, _ in timeline]
    with work_directory(output.parent) as work:
        boards = Boards(picture, match.names, (args.logo1, args.logo2), work, match.sport)
        if args.preview:
            preview_frames(points, pieces, timeline, times, picture, boards, output, work)
            return
        encoder = choose_encoder(picture, args.encoder, work)
        pcm = work / "audio.pcm"
        entries = []
        for index, piece in enumerate(pieces, 1):
            print(f"Rendering piece {index}/{len(pieces)} from {piece.clip.path.name} "
                  f"at {piece.start:.2f} s ({float(piece.frames / picture.rate):.2f} s)", flush=True)
            filename = f"piece-{index:04d}.mp4"
            changes = piece_states(piece, timeline, times, picture.rate, final_piece=index == len(pieces))
            encode_piece(piece, changes, picture, boards, encoder, work, filename)
            append_audio(piece, picture.rate, pcm)
            entries.append((filename, piece.first_frame, piece.end_frame))
        if pcm.stat().st_size != sample_at(frames, picture.rate) * 4:
            raise VideoError("The continuous audio track has the wrong sample count.")
        listing = work / "video.ffconcat"
        write_concat(listing, entries, picture.rate)
        completed = work / "finished.mp4"
        mux_video(listing, pcm, completed, picture, frames)
        dest = publish(completed, output)
        print(f"Saved {dest}")


def nonnegative_argument(value):
    try:
        parsed = number(value, "Seconds")
        if parsed >= 0:
            return parsed
    except VideoError:
        pass
    raise argparse.ArgumentTypeError("Use a number of seconds of zero or more.")


def arguments(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", metavar="MATCH_FOLDER", nargs="?", type=Path)
    parser.add_argument("--match", type=Path, metavar="FILE", help="scorekeeper match JSON")
    parser.add_argument("--clips", type=Path, nargs="+", metavar="CLIP", help="camera clips in playback order")
    parser.add_argument("-o", "--output", type=Path, metavar="OUT", help="output MP4 path")
    sync = parser.add_mutually_exclusive_group()
    sync.add_argument("--first-point", type=parse_time, metavar="TIME", help="first point in the joined footage")
    sync.add_argument("--offset", type=float, metavar="SECONDS", help="shift added to the JSON offset")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--preview", action="store_true", help="save a few PNG frames for checking sync")
    mode.add_argument("--dry-run", action="store_true", help="print the plan without creating files")
    parser.add_argument("--sport", metavar="NAME|FILE",
                        help="volleyball (default), badminton, basketball or a sport settings file")
    parser.add_argument("--no-flash", action="store_true", help="do not flash a new score in the team colour")
    parser.add_argument("--lead-in", type=nonnegative_argument, default=15, metavar="SECONDS",
                        help="footage before the first point (default 15)")
    parser.add_argument("--lead-out", type=nonnegative_argument, default=15, metavar="SECONDS",
                        help="footage after the final point (default 15)")
    parser.add_argument("--keep-breaks", action="store_true", help="keep time-outs and breaks between sets")
    parser.add_argument("--logo1", type=Path, metavar="PNG", help="team 1 logo")
    parser.add_argument("--logo2", type=Path, metavar="PNG", help="team 2 logo")
    parser.add_argument("--height", type=int, metavar="PIXELS", help="cap the output height, e.g. 1080")
    parser.add_argument("--encoder", choices=("auto", "cpu"), default="auto", help="encoder selection (default auto)")
    return parser.parse_args(argv)


def run(args):
    match_path, paths = discover_inputs(args)
    match = read_match(match_path, args.sport)
    if args.no_flash:
        match.sport["pop_mode"] = "none"
    if args.offset is not None:
        number(args.offset, "Offset")
    if args.height is not None and args.height < 2:
        raise VideoError("--height must be at least 2 pixels.")
    shift = sync_shift(match, args.first_point, args.offset)
    bias = match.offset + shift
    output = args.output or match_path.with_name(f"{match_path.stem} - scoreboard.mp4")
    # Resolve the folder only. An existing symlink at the requested name is occupied.
    output = output.parent.resolve() / output.name
    if output.suffix.lower() != ".mp4":
        raise VideoError("Choose an output name ending in .mp4.")
    if not output.parent.is_dir():
        raise VideoError(f"The output folder does not exist: {output.parent}")
    clips = []
    for path in paths:
        if not path.is_file():
            raise VideoError(f"Could not find clip {path.name}.")
        clip = read_clip(path, skip_outputs=bool(args.folder))
        if clip:
            clips.append(clip)
    if not clips:
        raise VideoError("No camera clips found. Use MP4, MOV or M4V files.")
    print("Clip order:")
    for i, clip in enumerate(clips, 1):
        print(f"  {i}. {clip.path.name} ({clip.duration:.3f} s)")
    footage = sum(c.duration for c in clips)
    outside = [e.t + bias for e in match.events if not 0 <= e.t + bias < footage]
    if outside:
        print(f"Warning: {len(outside)} score event(s) outside the footage "
              f"({min(outside):.3f} to {max(outside):.3f} s; footage is 0 to {footage:.3f} s). "
              "Check --first-point or --offset.")
    points = [(e, e.t + bias) for e in scored_points(match.events) if 0 <= e.t + bias < footage]
    if not points:
        raise VideoError("No scored point falls inside the footage. Check the clip order and sync.")
    picture = picture_for(clips, args.height)
    frame_seconds = float(1 / picture.rate)
    begin = max(0, points[0][1] - args.lead_in)
    # Even with zero lead-out, show the final point for at least one frame when possible.
    end = min(footage, points[-1][1] + max(args.lead_out, frame_seconds))
    cuts = [] if args.keep_breaks else plan_cuts(match, points, bias, begin, end, frame_seconds)
    pieces = plan_pieces(clips, list(kept_ranges(begin, end, cuts)), picture.rate)
    if not pieces:
        raise VideoError("The selected footage is shorter than one output frame.")
    frames = pieces[-1].end_frame
    print(f"Sport: {match.sport['name']}")
    print(f"Sync: JSON offset {match.offset:+.3f} s, shift {shift:+.3f} s, total {bias:+.3f} s.")
    print(f"Keep footage from {begin:.3f} to {end:.3f} s, with {len(cuts)} break cut(s).")
    for start, stop in cuts:
        print(f"  Cut {start:.3f} to {stop:.3f} s")
    colour = ("HLG" if picture.transfer == "arib-std-b67" else "PQ") if picture.hdr else "SDR"
    print(f"Output: {picture.width}×{picture.height}, {float(picture.rate):.3f} fps, {colour}, "
          f"{frames:,} frames, {float(frames / picture.rate):.3f} s.")
    if args.dry_run:
        print(f"Proposed output: {available_name(output).name}")
    else:
        render(pieces, points, match, bias, picture, output, args)


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    try:
        run(arguments(argv))
    except KeyboardInterrupt:
        print("\nCancelled. Temporary work files were removed.", file=sys.stderr)
        return 130
    except (VideoError, OSError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
