# Make a volleyball match video

Put the camera clips and one match JSON exported from the phone scorekeeper in
the same folder. The script makes an MP4 with the score, set wins, serving team,
and set or match point on screen.

## Install

You need Python 3.10 or newer, FFmpeg with `ffprobe`, and Pillow (it draws the
scoreboard). Keep the bundled `fonts/` folder beside the script.

- **Mac (Apple Silicon or Intel)** — In Terminal, run
  `brew install python ffmpeg pillow`. Use `python3` in the commands below.
- **Windows** — Install Python 3 and FFmpeg (for example,
  `winget install --id Gyan.FFmpeg -e`). Open a new PowerShell window and check
  `python --version`, `ffmpeg -version`, and `ffprobe -version`. Then run
  `python -m pip install Pillow`.
- **Linux** — Install Python 3, FFmpeg and Pillow (often called `python3-pil` or
  `python3-pillow`) through your distribution's package manager. Use `python3`
  in the commands below.

If the script still says Pillow is missing, make a private Python setup in this
folder with `python3 -m venv .venv`, then
`.venv/bin/python -m pip install -r requirements.txt`, and use
`.venv/bin/python` in place of `python3`.

## Check sync and make the video

1. Find when the first point is scored in the footage. Use the time across
   the clips played in order. If it happens 42 seconds into a second clip and
   the first clip is 10 minutes long, use `10:42`.
2. Make a few PNGs and check that the scoreboard agrees with the first, middle,
   and final points shown.

   ```text
   python make_video.py "Match folder" --first-point 10:42 --preview
   ```

3. Run the same command with `--preview` removed. Use `--dry-run` to see
   the clip order, sync shift, cuts, and output length without creating files.

Folder mode reads MP4, MOV, and M4V files in natural filename order, so
`clip2.mov` comes before `clip10.mov`. Use explicit inputs to choose the files and
their order. The default output sits beside the match JSON, and repeat exports
get a numbered suffix.

```text
python make_video.py --match match.json --clips clip2.mov clip10.mov --first-point 42 -o "Match video.mp4"
```

The scorekeeper's event clock starts at START and excludes time paused on
the phone. The footage should follow that same clock, with each camera clip
starting immediately after the previous clip. The script adds the JSON's
offset and a shift to each event time. `--first-point` calculates the shift
from a time given as seconds, `MM:SS`, or `H:MM:SS`.
Use `--offset SECONDS` to enter the shift yourself, including a negative
number if needed.

## Options and limits

- `--lead-in SECONDS` and `--lead-out SECONDS` change the 15-second buffers.
  Long set breaks and time-outs are shortened with hard cuts. `--keep-breaks`
  keeps them.
- `--sport badminton` or `--sport basketball` changes the labels, colours and
  scoring rules. You can also give your own `.lua` or `.json` settings file; copy
  one from `../resolve-scripts/sports/`. Keep that folder if you use a sport name.
  The phone scorekeeper only knows volleyball rules, so check games won.
- A new point flashes in the team's colour. `--no-flash` turns that off.
- `--height 1080` caps the output height. `--encoder cpu` uses software
  encoding. The default tests hardware encoders before choosing one.
- `--logo1 TEAM1.png` and `--logo2 TEAM2.png` add optional logos.
- SDR exports as H.264. HLG and PQ export as 10-bit HEVC using the HDR base
  layer. Dolby Vision dynamic metadata is dropped. Use clips with the same
  colour format. HDR preview PNGs are for checking sync and layout.
- Sync uses one shift across the match. There is no automatic whistle,
  rally, or camera-gap detection, and no intro, highlights, or end card.

Run the synthetic tests with `python -B -m unittest -v` from this folder.
The tests were run on Windows. macOS and Linux have not been tested here.
