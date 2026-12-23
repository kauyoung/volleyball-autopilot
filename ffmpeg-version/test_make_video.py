import argparse
from fractions import Fraction
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

from PIL import Image, ImageChops

import make_video as mv


def event(t, a, b, set_no=1, sets1=0, sets2=0, serve=0):
    return dict(t=t, set=set_no, score1=a, score2=b, sets1=sets1, sets2=sets2, serve=serve)


def write_match(path, events, **fields):
    path.write_text(json.dumps(dict(version=1, team1="Home Team", team2="Away Team",
                                    events=events, **fields)), encoding="utf-8")
    return path


class MatchTests(unittest.TestCase):
    def match(self, events, sport=None, **fields):
        with mv.work_directory(mv.HERE) as tmp:
            return mv.read_match(write_match(Path(tmp) / "match.json", events, **fields), sport)

    def test_parse_and_sync(self):
        match = self.match([event(0, 0, 0), event(11.5, 1, 0), event(14, 1, 0)],
                           offset=2.25, timeouts=[dict(t=30, wms=5000, endW=45000)])
        self.assertEqual(match.timeouts, [(30, 70)])
        self.assertEqual([p.t for p in mv.scored_points(match.events)], [11.5])
        for value, expected in [("1:02.5", 62.5), ("1:01:08", 3668), ("62.5", 62.5)]:
            self.assertEqual(mv.parse_time(value), expected)
        for value in ["1:60", "1:61:00", "-2", "nan", "1:2:3:4", "a"]:
            with self.subTest(value=value), self.assertRaises(argparse.ArgumentTypeError):
                mv.parse_time(value)
        self.assertEqual(mv.sync_shift(match, 20, None), 6.25)
        self.assertEqual(mv.sync_shift(match, None, -2), -2)
        self.assertEqual(mv.nearest_rate("59.976"), Fraction(60000, 1001))
        self.assertEqual(mv.nearest_rate("60"), 60)

    def test_bad_json_event(self):
        with self.assertRaisesRegex(mv.VideoError, "Event 2"):
            self.match([event(2, 0, 0), event(1, 1, 0)])

    def test_breaks_and_overlapping_timeouts(self):
        rows = [event(20, 1, 0), event(40, 25, 17), event(130, 0, 1, 2),
                event(175, 1, 1, 2), event(260, 2, 1, 2)]
        match = self.match(rows, timeouts=[dict(t=95, wms=10000, endW=40000),
                                          dict(t=145), dict(t=185), dict(t=231)])
        points = [(e, e.t) for e in mv.scored_points(match.events)]
        cuts = mv.plan_cuts(match, points, 0, 5, 275, 1/30)
        self.assertEqual(cuts, [(50, 122), (190, 245)])
        self.assertEqual(list(mv.kept_ranges(5, 275, cuts)),
                         [(5, 50), (122, 190), (245, 275)])
        match = self.match(rows, timeouts=[dict(t=145, wms=10000, endW=80000)])
        cuts = mv.plan_cuts(match, points, 0, 5, 275, 1/30)
        self.assertAlmostEqual(cuts[1][1], 175 - 1/30)

    def test_point_tags(self):
        cases = [
            ({}, event(1, 24, 23), ("SET POINT", "")),
            ({}, event(1, 24, 24), ("", "")),
            ({}, event(1, 24, 25, 2, 0, 1), ("", "MATCH POINT")),
            ({}, event(1, 14, 13, 3, 1, 1), ("MATCH POINT", "")),
            ({}, event(1, 25, 23, 2, 2, 0), ("", "")),
            (dict(forcedSets=[1]), event(1, 24, 23, sets1=1), ("", "")),
            (dict(format=dict(mode="fixed", sets=2)), event(1, 24, 23, 2, 1, 0), ("SET POINT", "")),
            (dict(format=dict(mode="open", pts=15)), event(1, 13, 14, 6, 1, 4), ("", "SET POINT")),
            (dict(format=dict(mode="best", sets=5)), event(1, 14, 13, 3, 2, 0), ("MATCH POINT", "")),
            (dict(format=dict(mode="best", sets=5)), event(1, 13, 14, 5, 2, 2), ("", "MATCH POINT")),
        ]
        for fields, row, result in cases:
            with self.subTest(fields=fields, row=row):
                match = self.match([row], **fields)
                self.assertEqual(mv.point_tags(match, match.events[0], True), result)

    def test_badminton_rules(self):
        # The phone writes volleyball targets, which badminton must ignore.
        phone = dict(mode="best", sets=3, pts=25, decider=15)
        for row, result in [
            (event(1, 20, 18), ("GAME POINT", "")), (event(1, 21, 18), ("", "")),
            (event(1, 20, 20), ("", "")), (event(1, 21, 20), ("GAME POINT", "")),
            (event(1, 29, 29), ("GAME POINT", "GAME POINT")), (event(1, 30, 29), ("", "")),
            (event(1, 29, 29, 2, 1, 0), ("MATCH POINT", "GAME POINT")),
            (event(1, 14, 13, 3, 1, 1), ("", "")),
            (event(1, 18, 20, 3, 1, 1), ("", "MATCH POINT")),
        ]:
            with self.subTest(row=row):
                match = self.match([row], sport="badminton", format=phone)
                self.assertEqual(mv.point_tags(match, match.events[0], True), result)

    def test_sport_files(self):
        self.assertEqual(mv.sport_settings("volleyball"), mv.DEFAULT_SPORT)
        basketball = mv.sport_settings("Basketball")
        self.assertEqual((basketball["period_label"], basketball["show_sets"], basketball["show_serve"],
                          basketball["pop_mode"]), ("Q", False, False, "increase"))
        self.assertEqual(basketball["team1_rgb"], (0.96, 0.55, 0.18))
        match = self.match([event(1, 1, 0)], sport="badminton")
        self.assertEqual(match.sport["period_label"], "GAME")
        self.assertEqual(mv.sport_settings(None, {"show_serve": False})["show_serve"], False)
        for bad in ({"team1_rgb": "red"}, {"show_sets": "yes"}, {"win_by": 0}, {"pop_mode": "x"}):
            with self.subTest(bad=bad), self.assertRaisesRegex(mv.VideoError, "Sport setting"):
                mv.sport_settings(None, bad)
        with self.assertRaisesRegex(mv.VideoError, "badminton, basketball, volleyball"):
            mv.sport_settings("curling")

    def test_score_flash(self):
        def flashes(rows, sport=None):
            return [(round(t, 2), state[1], state[2], state[-1])
                    for t, state in mv.state_timeline(self.match(rows, sport=sport), 0)]
        rows = [event(0, 0, 0), event(1, 1, 0), event(1.2, 2, 0), event(5, 2, 1), event(9, 2, 0)]
        self.assertEqual(flashes(rows), [(0, 0, 0, 0), (1, 1, 0, 1), (1.2, 2, 0, 1), (1.75, 2, 0, 0),
                                         (5, 2, 1, 2), (5.55, 2, 1, 0), (9, 2, 0, 0)])
        three = [event(0, 0, 0), event(1, 0, 3)]
        self.assertEqual(flashes(three)[-1], (1, 0, 3, 0))
        self.assertEqual(flashes(three, "basketball")[1:], [(1, 0, 3, 2), (1.55, 0, 3, 0)])

    def test_timeline_across_a_cut_and_final_repeat(self):
        rows = [event(0, 0, 0), event(1, 1, 0), event(3.22, 25, 23, sets1=1),
                event(9.10, 0, 1, 2, 1), event(12, 0, 25, 2, 1, 1),
                event(13, 0, 25, 2, 1, 1)]
        timeline = mv.state_timeline(self.match(rows), 0)
        self.assertEqual(len(timeline), 6)  # five scores and the end of one flash
        clip = mv.Clip(Path("clip.mov"), 0, None, 0, 20, Fraction(320), Fraction(180),
                       Fraction(30), "", "", "")
        pieces = mv.plan_pieces([clip], [(0, 4.02), (8, 14)], Fraction(30))
        times = [t for t, _ in timeline]
        self.assertEqual(pieces[0].frames, 121)
        self.assertEqual(pieces[1].end_frame, 301)
        changes = mv.piece_states(pieces[1], timeline, times, Fraction(30))
        self.assertEqual(changes[0][1][:3], (1, 25, 23))
        self.assertEqual(changes[1], (33, (2, 0, 1, 1, 0, 0, "", "", 0)))
        last = (2, 25, 23, 1, 0, 1, "", "", 0)
        changes = mv.piece_states(pieces[1], [(13.999, last)], [13.999], Fraction(30),
                                  final_piece=True)
        self.assertEqual(changes[-1], (179, last))

    def test_concat_quoting(self):
        self.assertEqual(mv.concat_quote("a b's % café.mp4"), "'a b'\\''s % café.mp4'")
        with mv.work_directory(mv.HERE) as tmp:
            path = Path(tmp) / "list.txt"
            mv.write_concat(path, [("a b's % café.mp4", 0, 1), ("b.png", 1, 2)],
                            Fraction(30), image_list=True)
            self.assertEqual(path.read_text(encoding="utf-8").splitlines(), [
                "ffconcat version 1.0", "file 'a b'\\''s % café.mp4'", "option framerate 30",
                "duration 0.033333", "file 'b.png'", "option framerate 30", "duration 0.033334",
            ])

    def test_folder_discovery(self):
        with mv.work_directory(mv.HERE) as tmp:
            root = Path(tmp)
            for name in ["match.JSON", "clip10.mp4", "clip2.MOV", "._extra.json", "._clip1.mp4"]:
                (root / name).touch()
            args = mv.arguments([str(root), "--dry-run"])
            match, clips = mv.discover_inputs(args)
            self.assertEqual(match.name, "match.JSON")
            self.assertEqual([path.name for path in clips], ["clip2.MOV", "clip10.mp4"])
            (root / "second.json").touch()
            with self.assertRaisesRegex(mv.VideoError, "match.JSON, second.json"):
                mv.discover_inputs(args)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg and ffprobe required")
class RenderTests(unittest.TestCase):
    def ffmpeg(self, *args):
        result = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", *map(str, args)],
                                capture_output=True, check=False, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
        return result.stdout

    def cli(self, *args):
        result = subprocess.run([sys.executable, "-B", str(mv.HERE / "make_video.py"), *map(str, args)],
                                capture_output=True, check=False, timeout=75, encoding="utf-8",
                                env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def test_render_preview_sync_and_non_overwrite(self):
        with mv.work_directory(mv.HERE, prefix="Camera's café 100% ") as tmp:
            root = Path(tmp)
            input1 = root / "clip 2's %.mov"
            input2 = root / "clip 10.mp4"
            source = "color=c=gray:s=320x180:r=30000/1001:d=2.002"
            self.ffmpeg("-f", "lavfi", "-i", source, "-itsoffset", "0.4", "-f", "lavfi",
                        "-i", "sine=frequency=440:duration=1.5", "-c:v", "libx264",
                        "-c:a", "aac", input1)
            self.ffmpeg("-f", "lavfi", "-i", source, "-c:v", "libx264", input2)
            match = write_match(root / "match.json",
                                [event(0, 0, 0), event(1, 1, 0), event(2.5, 2, 0, serve=1),
                                 event(3.3, 2, 1, serve=2), event(3.8, 2, 1, serve=2)])
            output = root / "Custom café's 100%.mp4"
            plan = self.cli(root, "--dry-run", "--first-point", "0:01")
            self.assertLess(plan.index(input1.name), plan.index(input2.name))
            self.assertIn("120 frames", plan)
            result = self.cli(root, "-o", output, "--encoder", "cpu")
            self.assertIn("Verified 120 frames", result)
            data = mv.probe(output)
            video, audio = data["streams"]
            self.assertEqual(video["nb_frames"], "120")
            self.assertAlmostEqual(float(data["format"]["duration"]), 4.004, places=3)
            self.assertEqual((audio["codec_name"], audio["channels"], audio["sample_rate"]),
                             ("aac", 2, "48000"))

            # 1.000 s lies just before frame 30 at 29.97 fps.
            raw = self.ffmpeg("-i", output, "-vf", "select=between(n\\,29\\,32)",
                              "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1")
            size = 320*180*3
            images = [Image.frombytes("RGB", (320, 180), raw[i:i+size]).crop((140, 142, 182, 162))
                      for i in range(0, len(raw), size)]
            self.assertEqual(len(images), 4)

            def difference(a, b):
                return sum(ImageChops.difference(a, b).tobytes())
            self.assertGreater(difference(images[0], images[1]), 4000)
            self.assertLess(difference(images[1], images[2]), 1000)
            self.assertLess(difference(images[2], images[3]), 1000)

            # Delayed audio remains delayed, and the second clip has silence.
            def rms(start):
                raw_audio = self.ffmpeg("-ss", start, "-i", output, "-t", "0.15",
                                        "-map", "0:a", "-f", "s16le", "pipe:1")
                samples = [int.from_bytes(raw_audio[i:i+2], "little", signed=True)
                           for i in range(0, len(raw_audio), 2)]
                return (sum(s*s for s in samples) / len(samples)) ** .5
            self.assertLess(rms("0.05"), 10)
            self.assertGreater(rms("0.7"), 1000)
            self.assertLess(rms("2.6"), 10)
            original = output.read_bytes()
            second = self.cli(root, "-o", output, "--encoder", "cpu")
            self.assertNotIn(f"from {output.name}", second)
            self.assertEqual(output.read_bytes(), original)
            self.assertTrue(output.with_name(output.stem + " (2).mp4").is_file())

            preview = self.cli("--match", match, "--clips", input1, input2,
                               "-o", output, "--preview")
            self.assertEqual(preview.count("Preview at"), 3)
            stills = sorted(root.glob("*preview*.png"))
            self.assertEqual(len(stills), 3)
            with Image.open(stills[0]) as first, Image.open(stills[-1]) as final:
                self.assertEqual(first.size, (320, 180))
                self.assertGreater(difference(first, final), 4000)
            self.assertEqual(len(list(root.glob(".scoreboard-work-*"))), 0)

            silent = self.cli("--match", match, "--clips", input2, "--encoder", "cpu",
                              "-o", root / "silent.mp4")
            self.assertIn("Audio is silent", silent)
            self.assertIn("score event(s) outside the footage", silent)
            self.assertIn("Verified 60 frames", silent)

    def test_loudness_step_keeps_exact_length(self):
        # Long, loud enough audio uses the linear loudnorm mode, unlike the short tone above.
        with mv.work_directory(mv.HERE) as root:
            pcm, output = root / "noise.pcm", root / "noise.mp4"
            count = 30 * mv.AUDIO_RATE + 1440
            self.ffmpeg("-f", "lavfi", "-i", f"anoisesrc=a=0.1:r={mv.AUDIO_RATE}:d=31",
                        "-af", f"atrim=end_sample={count}", "-ac", "2", "-f", "s16le", pcm)
            loudnorm = mv.measure_audio(pcm)
            self.assertIsNotNone(loudnorm)
            self.ffmpeg(*mv.audio_input(pcm), "-af", mv.finish_audio(loudnorm, count),
                        "-c:a", "aac", output)
            self.assertEqual(int(mv.probe(output)["streams"][0]["duration_ts"]), count)

    def test_rotated_hdr_variable_rate_and_cut(self):
        with mv.work_directory(mv.HERE) as root:
            source = root / "HDR source.mp4"
            rotated = root / "HDR rotated.mov"
            output = root / "HDR finished.mp4"
            # 240x160 with 4:3 pixel aspect ratio becomes 160x320 after rotation.
            # Drop one frame from the unchanged 60 fps timestamps to make VFR.
            self.ffmpeg("-f", "lavfi", "-i", "testsrc2=s=240x160:r=60:d=5",
                        "-vf", "select=not(eq(n\\,85)),setsar=4/3,format=yuv420p10le,"
                        "setparams=range=limited:color_primaries=bt2020:color_trc=arib-std-b67:colorspace=bt2020nc",
                        "-fps_mode", "vfr", "-c:v", "libx265", "-x265-params", "pools=2:log-level=error",
                        "-color_primaries", "bt2020", "-color_trc", "arib-std-b67",
                        "-colorspace", "bt2020nc", "-output_ts_offset", "2", source)
            self.ffmpeg("-display_rotation", "90", "-copyts", "-i", source, "-c", "copy", rotated)
            clip = mv.read_clip(rotated, False)
            self.assertEqual((clip.display_width, clip.display_height), (160, 320))
            self.assertEqual(clip.rate, Fraction(299, 5))
            self.assertEqual(clip.transfer, "arib-std-b67")
            match = write_match(root / "match.json", [event(2.45, 1, 0), event(3.05, 1, 1, serve=2)])
            result = self.cli("--match", match, "--clips", rotated, "--encoder", "cpu",
                              "--lead-in", ".15", "--lead-out", ".15", "--height", "240", "-o", output)
            self.assertIn("portrait", result)
            self.assertIn("Verified 54 frames", result)
            stream = mv.probe(output)["streams"][0]
            self.assertEqual((stream["width"], stream["height"], stream["sample_aspect_ratio"]),
                             (120, 240, "1:1"))
            self.assertEqual((stream["pix_fmt"], stream["codec_tag_string"], stream["color_transfer"],
                              stream["color_primaries"], stream["color_space"]),
                             ("yuv420p10le", "hvc1", "arib-std-b67", "bt2020", "bt2020nc"))
            self.assertFalse(any("rotation" in side for side in stream.get("side_data_list", [])))


if __name__ == "__main__":
    unittest.main()
