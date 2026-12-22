#!/usr/bin/env python3
"""
Standalone macOS + ffmpeg scoreboard overlay renderer.

Applies a match JSON file directly to a video without DaVinci Resolve, using
the same sport configs as resolve-scripts/ (default: volleyball).

On macOS it renders transparent RGBA PNGs per scoreboard state with AppKit via
`osascript -l JavaScript` (no pip packages required), then composites them onto
the video in one `ffmpeg` pass with hardware encoding (`h264_videotoolbox`) and
automatic fallback to `libx264`.

Usage:
  python3 tools/render-overlay.py <video> <match.json> <output.mp4> [options]

Options:
  --sport <name|path>   Preset (volleyball, badminton, basketball) or path to
                        a .json or simple .lua sport config file.
  --offset <sec>        Extra seconds added to every event timestamp.
  --codec <name>        ffmpeg video encoder (default: h264_videotoolbox on
                        macOS, else libx264).
  --bitrate <rate>      Target bitrate for VideoToolbox (default: auto-matched
                        to input bitrate or 12M).
  --crf <int>           CRF for libx264/libx265 (default: 18).
  --serve-icon <path>   Override serve/possession indicator PNG path.
  --logo <path>         Optional Team 1 logo PNG path.
  --flash-sec <sec>     Duration of scoring-team colour flash (default: 0.55;
                        0 disables flash states).
  --start <sec>         Trim start time (optional, for quick previews).
  --duration <sec>      Trim duration (optional, for quick previews).
  --keep-pngs <dir>     Keep rendered overlay PNGs in this directory.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SERVE_ICON = REPO_ROOT / "assets" / "volleyball-serve-icon-bold.png"

PRESETS: dict[str, dict[str, Any]] = {
    "volleyball": {
        "name": "Volleyball",
        "period_label": "SET",
        "sets_label": "SETS",
        "show_sets": True,
        "show_serve": True,
        "serve_icon": str(DEFAULT_SERVE_ICON),
        "team1_rgb": [0.439, 0.835, 0.286],
        "team2_rgb": [0.42, 0.74, 1.00],
        "show_point_tags": True,
        "point_tag_set": "SET POINT",
        "point_tag_match": "MATCH POINT",
        "sets_to_win": 2,
        "set_target": 25,
        "decider_target": 15,
        "decider_from_set": 3,
        "win_by": 2,
        "pop_mode": "plus1",
        "names_uppercase": True,
        "bar_width": 0.85,
        "bar_raise": 0.025,
        "overall_size": 0.70,
    },
    "badminton": {
        "name": "Badminton",
        "period_label": "GAME",
        "sets_label": "GAMES",
        "show_sets": True,
        "show_serve": True,
        "serve_icon": str(DEFAULT_SERVE_ICON),
        "team1_rgb": [0.439, 0.835, 0.286],
        "team2_rgb": [0.42, 0.74, 1.00],
        "show_point_tags": True,
        "point_tag_set": "GAME POINT",
        "point_tag_match": "MATCH POINT",
        "sets_to_win": 2,
        "set_target": 21,
        "decider_target": 21,
        "decider_from_set": 3,
        "win_by": 2,
        "pop_mode": "plus1",
        "names_uppercase": True,
        "bar_width": 0.85,
        "bar_raise": 0.025,
        "overall_size": 0.70,
    },
    "basketball": {
        "name": "Basketball",
        "period_label": "Q",
        "sets_label": "",
        "show_sets": False,
        "show_serve": False,
        "serve_icon": None,
        "team1_rgb": [0.96, 0.55, 0.18],
        "team2_rgb": [0.42, 0.74, 1.00],
        "show_point_tags": False,
        "pop_mode": "increase",
        "names_uppercase": True,
        "bar_width": 0.85,
        "bar_raise": 0.025,
        "overall_size": 0.70,
    },
}


def parse_simple_lua_table(text: str) -> dict[str, Any]:
    """Parse a flat `return { key = value, ... }` sport config Lua file."""
    cfg: dict[str, Any] = {}
    for raw_line in text.splitlines():
        line = re.sub(r"--.*$", "", raw_line).strip()
        if not line or line.startswith("return") or line in ("{", "}"):
            continue
        m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.+?),?$", line)
        if not m:
            continue
        key, val = m.group(1), m.group(2).strip()
        if val == "true":
            cfg[key] = True
        elif val == "false":
            cfg[key] = False
        elif val == "nil":
            cfg[key] = None
        elif (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
            cfg[key] = val[1:-1]
        elif val.startswith("{") and val.endswith("}"):
            nums = [float(x.strip()) for x in val[1:-1].split(",") if x.strip()]
            cfg[key] = nums
        else:
            try:
                cfg[key] = float(val) if "." in val else int(val)
            except ValueError:
                pass
    return cfg


def load_sport_config(sport_arg: str | None, match: dict[str, Any]) -> dict[str, Any]:
    cfg = dict(PRESETS["volleyball"])
    if sport_arg:
        key = sport_arg.lower()
        p = Path(sport_arg)
        if key in PRESETS and not p.exists():
            cfg.update(PRESETS[key])
        elif p.exists():
            raw = p.read_text(encoding="utf-8")
            if p.suffix.lower() == ".json":
                cfg.update(json.loads(raw))
            elif p.suffix.lower() == ".lua":
                cfg.update(parse_simple_lua_table(raw))
            else:
                raise SystemExit(f"Unsupported sport config extension: {p}")
        else:
            # Also allow referencing resolve-scripts/sports/<name>.lua by stem
            lua_candidate = REPO_ROOT / "resolve-scripts" / "sports" / f"{key}.lua"
            if lua_candidate.exists():
                cfg.update(parse_simple_lua_table(lua_candidate.read_text(encoding="utf-8")))
            else:
                raise SystemExit(
                    f"Unknown sport '{sport_arg}'. Use one of {sorted(PRESETS)} or a path to a .json/.lua config."
                )

    # Allow optional per-match inline overrides in match["sport"]
    if isinstance(match.get("sport"), dict):
        cfg.update(match["sport"])

    # Honor show_serve default when serve_icon is explicitly false
    if cfg.get("serve_icon") is False:
        cfg["show_serve"] = False
    if cfg.get("show_serve") and not cfg.get("serve_icon"):
        cfg["serve_icon"] = str(DEFAULT_SERVE_ICON)
    return cfg


def probe_video(video_path: Path) -> tuple[int, int, float, float, int | None]:
    cmd = [
        "ffprobe", "-v", "error",
        "-select_streams", "v:0",
        "-show_entries", "stream=width,height,r_frame_rate,bit_rate:format=duration,bit_rate",
        "-of", "json",
        str(video_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    data = json.loads(res.stdout)
    stream = data["streams"][0]
    fmt = data.get("format", {})
    w, h = int(stream["width"]), int(stream["height"])
    num, den = stream["r_frame_rate"].split("/")
    fps = float(num) / float(den) if float(den) else 30.0
    duration = float(fmt.get("duration") or 0.0)
    bitrate_raw = stream.get("bit_rate") or fmt.get("bit_rate")
    bitrate = int(bitrate_raw) if bitrate_raw else None
    return w, h, fps, duration, bitrate


def compute_tags(
    ev: dict[str, Any], cfg: dict[str, Any], match_fmt: dict[str, Any]
) -> tuple[str, str]:
    if not cfg.get("show_point_tags", True):
        return "", ""
    mode = match_fmt.get("mode", "best")
    fmt_best = (mode == "best")
    sets_to_win = int(cfg.get("sets_to_win", 2))
    pts = int(match_fmt.get("pts") or cfg.get("set_target", 25))
    decider = int(match_fmt.get("decider") or cfg.get("decider_target", 15))
    decider_from = int(cfg.get("decider_from_set", 3))
    win_by = int(cfg.get("win_by", 2))
    set_no = int(ev.get("set", 1))
    target = decider if (fmt_best and set_no >= decider_from) else pts

    sc = [int(ev.get("score1", 0)), int(ev.get("score2", 0))]
    sets = [int(ev.get("sets1", 0)), int(ev.get("sets2", 0))]
    hi, lo = max(sc), min(sc)
    set_over = hi >= target and (hi - lo) >= win_by

    tag_set = str(cfg.get("point_tag_set", "SET POINT"))
    tag_match = str(cfg.get("point_tag_match", "MATCH POINT"))
    out = []
    for i in (0, 1):
        me, them = sc[i], sc[1 - i]
        sp = (not set_over) and (me + 1 >= target) and ((me + 1) - them >= win_by)
        mp = sp and fmt_best and (sets[i] + 1 >= sets_to_win)
        out.append((tag_match if mp else tag_set) if sp else "")
    return out[0], out[1]


def build_timeline(
    match: dict[str, Any],
    cfg: dict[str, Any],
    video_duration: float,
    extra_offset: float,
    flash_sec: float,
    clip_start: float,
    clip_duration: float | None,
) -> list[dict[str, Any]]:
    base_offset = float(match.get("offset") or 0.0) + extra_offset
    match_fmt = match.get("format") if isinstance(match.get("format"), dict) else {}
    period_label = str(cfg.get("period_label", "SET"))
    pop_mode = str(cfg.get("pop_mode", "plus1"))
    win_end = clip_start + clip_duration if clip_duration else video_duration

    raw_events = sorted(match["events"], key=lambda e: float(e["t"]))
    states: list[dict[str, Any]] = []
    prev_s1 = prev_s2 = prev_set = None

    for idx, ev in enumerate(raw_events):
        t = float(ev["t"]) + base_offset
        s1 = int(ev.get("score1", 0))
        s2 = int(ev.get("score2", 0))
        st1 = int(ev.get("sets1", 0))
        st2 = int(ev.get("sets2", 0))
        set_no = int(ev.get("set", 1))
        serve = int(ev.get("serve", 0))
        tag1, tag2 = compute_tags(ev, cfg, match_fmt)

        flash = 0
        if pop_mode != "none" and prev_set == set_no and prev_s1 is not None and prev_s2 is not None:
            if pop_mode == "increase":
                if s1 > prev_s1:
                    flash = 1
                elif s2 > prev_s2:
                    flash = 2
            else:
                if s1 == prev_s1 + 1:
                    flash = 1
                elif s2 == prev_s2 + 1:
                    flash = 2

        prev_s1, prev_s2, prev_set = s1, s2, set_no

        base_state = {
            "score1": str(s1),
            "score2": str(s2),
            "sets1": str(st1),
            "sets2": str(st2),
            "period": f"{period_label} {set_no}",
            "serve": serve,
            "tag1": tag1,
            "tag2": tag2,
        }

        next_t = float(raw_events[idx + 1]["t"]) + base_offset if idx + 1 < len(raw_events) else win_end
        if flash and flash_sec > 0 and next_t - t > 0.15:
            f_end = min(t + flash_sec, next_t)
            states.append({"t0": t, "t1": f_end, "flash": flash, **base_state})
            if next_t > f_end:
                states.append({"t0": f_end, "t1": next_t, "flash": 0, **base_state})
        else:
            states.append({"t0": t, "t1": next_t, "flash": 0, **base_state})

    # Clip to [clip_start, win_end] and convert to output-relative times
    clipped: list[dict[str, Any]] = []
    if states and states[0]["t0"] > clip_start:
        # Hold initial blank (or first state if match starts at 0)
        clipped.append({"t0": 0.0, "t1": min(states[0]["t0"], win_end) - clip_start, "blank": True})

    for st in states:
        a = max(st["t0"], clip_start)
        b = min(st["t1"], win_end)
        if b - a <= 0.001:
            continue
        item = dict(st)
        item["t0"] = a - clip_start
        item["t1"] = b - clip_start
        item["blank"] = False
        clipped.append(item)

    if not clipped:
        clipped.append({"t0": 0.0, "t1": max(0.1, win_end - clip_start), "blank": True})
    return clipped


JXA_RENDERER = r"""
ObjC.import('AppKit');
ObjC.import('Foundation');

function rgba(arr, a) {
  return $.NSColor.colorWithSRGBRedGreenBlueAlpha(arr[0], arr[1], arr[2], a);
}

function pickFont(names, size) {
  for (var i = 0; i < names.length; i++) {
    var f = $.NSFont.fontWithNameSize(names[i], size);
    if (f && !f.isNil()) return f;
  }
  return $.NSFont.boldSystemFontOfSize(size);
}

function drawRoundedRect(x, y, w, h, r, fillColor, strokeColor, lineWidth) {
  var path = $.NSBezierPath.bezierPathWithRoundedRectXRadiusYRadius(
    $.NSMakeRect(x, y, w, h), r, r
  );
  if (fillColor) {
    fillColor.setFill;
    path.fill;
  }
  if (strokeColor && lineWidth > 0) {
    strokeColor.setStroke;
    path.setLineWidth(lineWidth);
    path.stroke;
  }
}

function drawText(str, font, color, cx, cy, align, tracking) {
  if (!str) return;
  var attrs = $.NSMutableDictionary.dictionary;
  attrs.setObjectForKey(font, $.NSFontAttributeName);
  attrs.setObjectForKey(color, $.NSForegroundColorAttributeName);
  if (tracking && tracking !== 0) {
    attrs.setObjectForKey($.NSNumber.numberWithDouble(tracking), $.NSKernAttributeName);
  }
  var nsStr = $.NSString.stringWithString(String(str));
  var size = nsStr.sizeWithAttributes(attrs);
  var drawX = cx - size.width / 2;
  if (align === 'left') drawX = cx;
  else if (align === 'right') drawX = cx - size.width;
  var drawY = cy - size.height / 2;
  nsStr.drawAtPointWithAttributes($.NSMakePoint(drawX, drawY), attrs);
}

function loadImage(path) {
  if (!path) return null;
  var img = $.NSImage.alloc.initWithContentsOfFile(String(path));
  if (!img || img.isNil()) return null;
  return img;
}

function renderOne(spec, cfg, W, H, serveImg, logoImg, outPath) {
  var rep = $.NSBitmapImageRep.alloc.initWithBitmapDataPlanesPixelsWidePixelsHighBitsPerSampleSamplesPerPixelHasAlphaIsPlanarColorSpaceNameBytesPerRowBitsPerPixel(
    null, W, H, 8, 4, true, false, $.NSCalibratedRGBColorSpace, 0, 0
  );
  rep.setSize($.NSMakeSize(W, H));

  var ctx = $.NSGraphicsContext.graphicsContextWithBitmapImageRep(rep);
  $.NSGraphicsContext.setCurrentContext(ctx);

  // Transparent background
  $.NSColor.clearColor.set;
  $.NSRectFill($.NSMakeRect(0, 0, W, H));

  if (!spec.blank) {
    var scale = cfg.overall_size || 0.70;
    var barRaise = cfg.bar_raise || 0.025;
    var barWFrac = cfg.bar_width || 0.85;
    var barHFrac = 0.115;

    // Match Fusion MasterSize Transform: scale about (0.5, 0.115), then shift +barRaise
    function fx(x) { return (0.5 + (x - 0.5) * scale) * W; }
    function fy(y) { return (0.115 + (y - 0.115) * scale + barRaise) * H; }
    function fw(w) { return w * scale * W; }
    function fh(h) { return h * scale * H; }

    var barL = 0.5 - barWFrac / 2;
    var barR = 0.5 + barWFrac / 2;
    var barX = fx(barL);
    var barY = fy(0.115 - barHFrac / 2);
    var barW = fw(barWFrac);
    var barH = fh(barHFrac);
    var barRadius = barH * 0.25;

    var cBlack = [0.008, 0.012, 0.012];
    var cWhite = [1.0, 1.0, 1.0];
    var cTeam1 = cfg.team1_rgb || [0.439, 0.835, 0.286];
    var cTeam2 = cfg.team2_rgb || [0.42, 0.74, 1.00];

    var lineW = Math.max(1.0, 0.0008 * scale * W);
    var sepCol = rgba(cWhite, 0.16);

    // Subtle drop shadow
    var sh = $.NSShadow.alloc.init;
    sh.setShadowOffset($.NSMakeSize(0, -Math.max(2, H * 0.003)));
    sh.setShadowBlurRadius(Math.max(4, H * 0.008));
    sh.setShadowColor(rgba([0, 0, 0], 0.55));
    sh.set;
    drawRoundedRect(barX, barY, barW, barH, barRadius, rgba(cBlack, 0.74), null, 0);
    // Reset shadow for subsequent sharp shapes/text
    var noSh = $.NSShadow.alloc.init;
    noSh.setShadowColor($.NSColor.clearColor);
    noSh.set;

    // Top sheen
    drawRoundedRect(
      barX + fw(0.025), fy(0.115 + 0.006), barW - fw(0.05), fh(0.045),
      barRadius * 0.4, rgba(cWhite, 0.05), null, 0
    );

    // Centre score cell
    var scX = fx(0.5 - 0.067);
    var scW = fw(0.134);
    rgba(cWhite, 0.12).setFill;
    $.NSBezierPath.fillRect($.NSMakeRect(scX, barY, scW, barH));

    // Centre score hairline divider
    rgba(cWhite, 0.50).setFill;
    $.NSBezierPath.fillRect($.NSMakeRect(fx(0.5) - lineW * 0.6, fy(0.115 - 0.036), lineW * 1.2, fh(0.072)));

    // Cell separators
    sepCol.setFill;
    $.NSBezierPath.fillRect($.NSMakeRect(fx(0.433) - lineW / 2, barY, lineW, barH));
    $.NSBezierPath.fillRect($.NSMakeRect(fx(0.567) - lineW / 2, barY, lineW, barH));
    if (cfg.show_sets) {
      $.NSBezierPath.fillRect($.NSMakeRect(fx(0.379) - lineW / 2, barY, lineW, barH));
      $.NSBezierPath.fillRect($.NSMakeRect(fx(0.621) - lineW / 2, barY, lineW, barH));
    }

    // Period tab ("SET 1" / "GAME 2" / "Q 3") joined to top of score cell
    var tabH = fh(0.052);
    var tabY = barY + barH;
    var tabR = Math.max(4, tabH * 0.22);
    var tabPath = $.NSBezierPath.bezierPath;
    tabPath.moveToPoint($.NSMakePoint(scX, tabY));
    tabPath.lineToPoint($.NSMakePoint(scX, tabY + tabH - tabR));
    tabPath.appendBezierPathWithArcWithCenterRadiusStartAngleEndAngleClockwise(
      $.NSMakePoint(scX + tabR, tabY + tabH - tabR), tabR, 180, 90, true
    );
    tabPath.lineToPoint($.NSMakePoint(scX + scW - tabR, tabY + tabH));
    tabPath.appendBezierPathWithArcWithCenterRadiusStartAngleEndAngleClockwise(
      $.NSMakePoint(scX + scW - tabR, tabY + tabH - tabR), tabR, 90, 0, true
    );
    tabPath.lineToPoint($.NSMakePoint(scX + scW, tabY));
    tabPath.closePath;
    rgba([0.162, 0.162, 0.162], 0.771).setFill;
    tabPath.fill;
    sepCol.setStroke;
    tabPath.setLineWidth(lineW);
    tabPath.stroke;

    // Subtle bar outline
    drawRoundedRect(barX, barY, barW, barH, barRadius, null, sepCol, lineW);

    // Outer team accent bars
    var accW = Math.max(2, fw(0.0028));
    var accH = fh(0.070);
    drawRoundedRect(fx(barL + 0.0085) - accW / 2, fy(0.115) - accH / 2, accW, accH, accW / 2, rgba(cTeam1, 1.0), null, 0);
    drawRoundedRect(fx(barR - 0.0085) - accW / 2, fy(0.115) - accH / 2, accW, accH, accW / 2, rgba(cTeam2, 1.0), null, 0);

    // Fonts (use Barlow Condensed if installed, else clean system condensed/bold sans)
    var nameFont = pickFont(['BarlowCondensed-Bold', 'Barlow Condensed Bold', 'ArialNarrow-Bold', 'HelveticaNeue-CondensedBold', 'HelveticaNeue-Bold'], fh(0.044));
    var scoreFont = pickFont(['BarlowCondensed-SemiBold', 'Barlow Condensed SemiBold', 'ArialNarrow-Bold', 'HelveticaNeue-CondensedBold', 'HelveticaNeue-Bold'], fh(0.082));
    var setsNumFont = pickFont(['BarlowCondensed-SemiBold', 'Barlow Condensed SemiBold', 'ArialNarrow-Bold', 'HelveticaNeue-CondensedBold', 'HelveticaNeue-Bold'], fh(0.050));
    var setsLblFont = pickFont(['BarlowCondensed-SemiBold', 'Barlow Condensed SemiBold', 'HelveticaNeue-Medium'], fh(0.019));
    var pillFont = pickFont(['BarlowCondensed-Bold', 'Barlow Condensed Bold', 'HelveticaNeue-CondensedBold', 'HelveticaNeue-Bold'], fh(0.030));
    var tagFont = pickFont(['BarlowCondensed-Bold', 'Barlow Condensed Bold', 'HelveticaNeue-CondensedBold', 'HelveticaNeue-Bold'], fh(0.028));

    // Team 1 logo (optional)
    var logoShift = 0;
    if (logoImg) {
      var lSize = barH * 0.78;
      var lX = fx(barL + 0.018);
      var lY = barY + (barH - lSize) / 2;
      logoImg.drawInRectFromRectOperationFraction(
        $.NSMakeRect(lX, lY, lSize, lSize), $.NSZeroRect, $.NSCompositingOperationSourceOver, 1.0
      );
      logoShift = (lX + lSize + fw(0.010)) - fx(barL + 0.023);
    }

    // Team names (outer-edge anchored)
    var t1Name = cfg.team1_display;
    var t2Name = cfg.team2_display;
    drawText(t1Name, nameFont, rgba(cWhite, 1.0), fx(barL + 0.023) + logoShift, fy(0.115), 'left', 0.5);
    drawText(t2Name, nameFont, rgba(cWhite, 1.0), fx(barR - 0.0215), fy(0.115), 'right', 0.5);

    // SETS / GAMES columns
    if (cfg.show_sets) {
      var sLbl = cfg.sets_label || 'SETS';
      drawText(sLbl, setsLblFont, rgba(cWhite, 0.45), fx(0.406), fy(0.139), 'center', 1.2);
      drawText(spec.sets1, setsNumFont, rgba(cWhite, 1.0), fx(0.406), fy(0.100), 'center', 0);
      drawText(sLbl, setsLblFont, rgba(cWhite, 0.45), fx(0.594), fy(0.139), 'center', 1.2);
      drawText(spec.sets2, setsNumFont, rgba(cWhite, 1.0), fx(0.594), fy(0.100), 'center', 0);
    }

    // Live scores (with brief colour flash on point scored)
    var sc1Col = (spec.flash === 1) ? rgba(cTeam1, 1.0) : rgba(cWhite, 1.0);
    var sc2Col = (spec.flash === 2) ? rgba(cTeam2, 1.0) : rgba(cWhite, 1.0);
    drawText(spec.score1, scoreFont, sc1Col, fx(0.466), fy(0.115), 'center', 0);
    drawText(spec.score2, scoreFont, sc2Col, fx(0.534), fy(0.115), 'center', 0);

    // Period label inside tab
    drawText(spec.period, pillFont, rgba(cWhite, 0.95), fx(0.5), tabY + tabH / 2, 'center', 0.8);

    // Serve / possession icon
    if (cfg.show_serve && serveImg && (spec.serve === 1 || spec.serve === 2)) {
      var iSize = fh(0.038);
      var ix = (spec.serve === 1) ? fx(0.361) : fx(0.639);
      var iy = fy(0.115);
      serveImg.drawInRectFromRectOperationFraction(
        $.NSMakeRect(ix - iSize / 2, iy - iSize / 2, iSize, iSize),
        $.NSZeroRect, $.NSCompositingOperationSourceOver, 1.0
      );
    }

    // Floating SET POINT / GAME POINT / MATCH POINT tags
    if (cfg.show_point_tags) {
      var tagW = fw(0.150);
      var tagH = fh(0.044);
      var tagY = barY + barH + fh(0.008);
      if (spec.tag1) {
        var t1x = fx(barL + 0.018);
        drawRoundedRect(t1x, tagY, tagW, tagH, tagH / 2, rgba(cBlack, 0.78), sepCol, lineW);
        drawText(spec.tag1, tagFont, rgba(cTeam1, 1.0), t1x + tagW / 2, tagY + tagH / 2, 'center', 0.6);
      }
      if (spec.tag2) {
        var t2x = fx(barR - 0.018) - tagW;
        drawRoundedRect(t2x, tagY, tagW, tagH, tagH / 2, rgba(cBlack, 0.78), sepCol, lineW);
        drawText(spec.tag2, tagFont, rgba(cTeam2, 1.0), t2x + tagW / 2, tagY + tagH / 2, 'center', 0.6);
      }
    }
  }

  ctx.flushGraphics;
  var png = rep.representationUsingTypeProperties($.NSBitmapImageFileTypePNG, $({}));
  png.writeToFileAtomically(String(outPath), true);
}

function run(argv) {
  var manifestPath = argv[0];
  var raw = $.NSString.stringWithContentsOfFileEncodingError(manifestPath, $.NSUTF8StringEncoding, null);
  var m = JSON.parse(ObjC.unwrap(raw));
  var serveImg = loadImage(m.cfg.serve_icon);
  var logoImg = loadImage(m.cfg.logo_path);
  for (var i = 0; i < m.jobs.length; i++) {
    renderOne(m.jobs[i].spec, m.cfg, m.width, m.height, serveImg, logoImg, m.jobs[i].out);
  }
  return 'Rendered ' + m.jobs.length + ' PNG(s)';
}
"""


def truncate_name(name: str, upper: bool, max_chars: int) -> str:
    s = name.upper() if upper else name
    if len(s) <= max_chars:
        return s
    return s[: max(1, max_chars - 3)].rstrip() + "..."


def run_ffmpeg_overlay(
    video_path: Path,
    concat_path: Path,
    out_path: Path,
    fps: float,
    codec: str,
    bitrate: int | None,
    crf: int,
    clip_start: float,
    clip_duration: float | None,
) -> None:
    cmd = ["ffmpeg", "-y"]
    if clip_start > 0:
        cmd += ["-ss", f"{clip_start:.3f}"]
    cmd += ["-i", str(video_path)]
    cmd += ["-f", "concat", "-safe", "0", "-i", str(concat_path)]
    if clip_duration is not None:
        cmd += ["-t", f"{clip_duration:.3f}"]

    cmd += [
        "-filter_complex", f"[1:v]fps={fps:.5f},format=rgba[ov];[0:v][ov]overlay=0:0:format=auto[v]",
        "-map", "[v]",
        "-map", "0:a?",
        "-c:a", "copy",
    ]

    if codec in ("h264_videotoolbox", "hevc_videotoolbox"):
        target_bps = bitrate or 12_000_000
        cmd += ["-c:v", codec, "-b:v", str(target_bps), "-pix_fmt", "yuv420p"]
    else:
        cmd += ["-c:v", codec, "-crf", str(crf), "-preset", "medium", "-pix_fmt", "yuv420p"]

    cmd += ["-movflags", "+faststart", str(out_path)]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        if codec == "h264_videotoolbox":
            print("h264_videotoolbox failed, retrying with libx264...", file=sys.stderr)
            run_ffmpeg_overlay(video_path, concat_path, out_path, fps, "libx264", bitrate, crf, clip_start, clip_duration)
            return
        raise RuntimeError(f"ffmpeg failed:\n{proc.stderr}")


def main() -> None:
    ap = argparse.ArgumentParser(description="Apply a match JSON scoreboard overlay using ffmpeg (macOS).")
    ap.add_argument("video", type=Path, help="Input video file")
    ap.add_argument("match_json", type=Path, help="Match JSON file")
    ap.add_argument("output", type=Path, help="Output video file (.mp4/.mov)")
    ap.add_argument("--sport", default=None, help="Preset name (volleyball/badminton/basketball) or .json/.lua config path")
    ap.add_argument("--offset", type=float, default=0.0, help="Extra seconds shift added to event timestamps")
    ap.add_argument("--codec", default=None, help="ffmpeg video encoder (default: h264_videotoolbox on macOS, else libx264)")
    ap.add_argument("--bitrate", default=None, help="VideoToolbox target bitrate, e.g. 12M or 25000000")
    ap.add_argument("--crf", type=int, default=18, help="CRF for libx264/libx265 (default: 18)")
    ap.add_argument("--serve-icon", type=Path, default=None, help="Override serve/possession PNG")
    ap.add_argument("--logo", type=Path, default=None, help="Optional Team 1 logo PNG")
    ap.add_argument("--flash-sec", type=float, default=0.55, help="Scoring-team colour flash duration (0 to disable)")
    ap.add_argument("--start", type=float, default=0.0, help="Start offset in seconds for quick preview")
    ap.add_argument("--duration", type=float, default=None, help="Duration in seconds for quick preview")
    ap.add_argument("--keep-pngs", type=Path, default=None, help="Keep generated PNGs in this directory")
    args = ap.parse_args()

    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        raise SystemExit("ERROR: ffmpeg and ffprobe must be on PATH.")
    if sys.platform != "darwin":
        raise SystemExit("ERROR: tools/render-overlay.py uses macOS AppKit via osascript for PNG rendering.")

    match = json.loads(args.match_json.read_text(encoding="utf-8"))
    if not match.get("events"):
        raise SystemExit("ERROR: match JSON has no 'events' array.")

    cfg = load_sport_config(args.sport, match)
    if args.serve_icon:
        cfg["serve_icon"] = str(args.serve_icon.resolve())
        cfg["show_serve"] = True
    if args.logo:
        cfg["logo_path"] = str(args.logo.resolve())
    else:
        cfg["logo_path"] = None

    upper = bool(cfg.get("names_uppercase", True))
    max_t1 = 16 if cfg.get("logo_path") else 21
    cfg["team1_display"] = truncate_name(str(match.get("team1") or "Home Team"), upper, max_t1)
    cfg["team2_display"] = truncate_name(str(match.get("team2") or "Away Team"), upper, 21)

    w, h, fps, vid_dur, vid_bps = probe_video(args.video)
    timeline = build_timeline(match, cfg, vid_dur, args.offset, args.flash_sec, args.start, args.duration)

    # Deduplicate identical visual states so each distinct overlay is rendered once
    def state_key(st: dict[str, Any]) -> tuple[Any, ...]:
        if st.get("blank"):
            return ("blank",)
        return (st["score1"], st["score2"], st["sets1"], st["sets2"], st["period"], st["serve"], st["tag1"], st["tag2"], st["flash"])

    tmp_ctx = None
    if args.keep_pngs:
        work_dir = args.keep_pngs.resolve()
        work_dir.mkdir(parents=True, exist_ok=True)
    else:
        tmp_ctx = tempfile.TemporaryDirectory(prefix="vb_overlay_")
        work_dir = Path(tmp_ctx.name)

    try:
        key_to_file: dict[tuple[Any, ...], Path] = {}
        jobs = []
        for st in timeline:
            k = state_key(st)
            if k not in key_to_file:
                out_png = work_dir / f"state_{len(key_to_file):04d}.png"
                key_to_file[k] = out_png
                jobs.append({"spec": {k2: v2 for k2, v2 in st.items() if k2 not in ("t0", "t1")}, "out": str(out_png)})

        manifest = {"width": w, "height": h, "cfg": cfg, "jobs": jobs}
        manifest_path = work_dir / "manifest.json"
        jxa_path = work_dir / "render.js"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        jxa_path.write_text(JXA_RENDERER, encoding="utf-8")

        print(f"Rendering {len(jobs)} scoreboard state(s) at {w}x{h} ({cfg.get('name', 'custom')})...")
        r = subprocess.run(["osascript", "-l", "JavaScript", str(jxa_path), str(manifest_path)], capture_output=True, text=True)
        if r.returncode != 0:
            raise SystemExit(f"ERROR rendering overlay PNGs:\n{r.stderr}")

        concat_path = work_dir / "states.ffconcat"
        lines = ["ffconcat version 1.0"]
        for st in timeline:
            png_path = key_to_file[state_key(st)]
            dur = max(0.001, st["t1"] - st["t0"])
            escaped = str(png_path).replace("'", "'\\''")
            lines.append(f"file '{escaped}'")
            lines.append(f"duration {dur:.6f}")
        # Repeat final frame per ffmpeg concat demuxer spec
        last_png = key_to_file[state_key(timeline[-1])]
        lines.append(f"file '{str(last_png).replace(chr(39), chr(39) + chr(92) + chr(39) + chr(39))}'")
        concat_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

        codec = args.codec or ("h264_videotoolbox" if sys.platform == "darwin" else "libx264")
        bitrate = None
        if args.bitrate:
            b = args.bitrate.strip().upper()
            if b.endswith("M"):
                bitrate = int(float(b[:-1]) * 1_000_000)
            elif b.endswith("K"):
                bitrate = int(float(b[:-1]) * 1_000)
            else:
                bitrate = int(b)
        elif vid_bps:
            bitrate = max(4_000_000, int(vid_bps * 1.1))

        args.output.parent.mkdir(parents=True, exist_ok=True)
        print(f"Compositing with ffmpeg ({codec}) -> {args.output}")
        run_ffmpeg_overlay(args.video, concat_path, args.output, fps, codec, bitrate, args.crf, args.start, args.duration)
        print(f"Done: {args.output}")
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


if __name__ == "__main__":
    main()
