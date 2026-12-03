#!/usr/bin/env python3
"""Build the v2 silent picture cut, timed to narration_lines_v2.json."""
from __future__ import annotations

import json
import math
import subprocess
from pathlib import Path

from PIL import Image, ImageFilter, ImageEnhance

ROOT = Path("/workspace/kiroween/video")
BUILD = ROOT / "build"
IMG = Path("/workspace/kiroween/reliquary/docs/img")
FPS = 30
W, H = 1920, 1080
OUTDIR = BUILD / "v2"


def run(cmd: list[str]) -> None:
    subprocess.run(cmd, check=True)


def snap(t: float) -> float:
    return round(t * FPS) / FPS


def frames(dur: float) -> int:
    return int(round(dur * FPS))


def still_zoom(src: Path, dest: Path, dur: float, z0: float = 1.0, z1: float = 1.05) -> None:
    n = frames(dur)
    tmp = dest.with_suffix(".frames")
    if tmp.exists():
        for p in tmp.iterdir():
            p.unlink()
        tmp.rmdir()
    tmp.mkdir(parents=True)
    im = Image.open(src).convert("RGB").resize((W, H), Image.Resampling.LANCZOS)
    for i in range(n):
        z = z0 + (z1 - z0) * (i / max(1, n - 1))
        cw, ch = int(W / z), int(H / z)
        left = (W - cw) // 2
        top = (H - ch) // 2
        crop = im.crop((left, top, left + cw, top + ch)).resize((W, H), Image.Resampling.LANCZOS)
        crop.save(tmp / f"{i:05d}.png", optimize=False)
    run([
        "ffmpeg", "-y", "-loglevel", "error",
        "-framerate", str(FPS), "-i", str(tmp / "%05d.png"),
        "-c:v", "libx264", "-crf", "18", "-preset", "veryfast",
        "-pix_fmt", "yuv420p", "-r", str(FPS), str(dest),
    ])
    for p in tmp.iterdir():
        p.unlink()
    tmp.rmdir()


def pan_screenshot(
    src: Path,
    dest: Path,
    dur: float,
    y0: float = 0.0,
    y1: float = 1.0,
    fit_width: int = 1680,
    hold_end: float = 0.0,
) -> None:
    """Vertical pan of a tall screenshot on a blurred, darkened bed."""
    n = frames(dur)
    hold_n = frames(hold_end)
    move_n = max(1, n - hold_n)
    tmp = dest.with_suffix(".frames")
    if tmp.exists():
        for p in tmp.iterdir():
            p.unlink()
        tmp.rmdir()
    tmp.mkdir(parents=True)
    raw = Image.open(src).convert("RGB")
    scale = fit_width / raw.width
    sw, sh = fit_width, int(round(raw.height * scale))
    sharp = raw.resize((sw, sh), Image.Resampling.LANCZOS)
    # blurred bed: scale to cover, blur, darken
    cover = raw.resize((W, int(round(raw.height * W / raw.width))), Image.Resampling.LANCZOS)
    travel = max(1, sh - H)
    y0px = int(round(y0 * travel))
    y1px = int(round(y1 * travel))
    for i in range(n):
        if i >= move_n:
            yi = y1px
        else:
            # ease in-out
            u = i / max(1, move_n - 1)
            u = u * u * (3 - 2 * u)
            yi = int(round(y0px + (y1px - y0px) * u))
        yi = max(0, min(travel, yi))
        # bed from a matching slice
        bed_h = cover.height
        bed_travel = max(1, bed_h - H)
        by = int(round(yi * bed_travel / travel)) if travel else 0
        by = max(0, min(bed_travel, by))
        bed = cover.crop((0, by, W, by + H)).filter(ImageFilter.GaussianBlur(28))
        bed = ImageEnhance.Brightness(bed).enhance(0.35)
        canvas = bed.copy()
        x = (W - sw) // 2
        # paste the visible window of the sharp image
        window = sharp.crop((0, yi, sw, yi + H))
        canvas.paste(window, (x, 0))
        canvas.save(tmp / f"{i:05d}.png", optimize=False)
    run([
        "ffmpeg", "-y", "-loglevel", "error",
        "-framerate", str(FPS), "-i", str(tmp / "%05d.png"),
        "-c:v", "libx264", "-crf", "18", "-preset", "veryfast",
        "-pix_fmt", "yuv420p", "-r", str(FPS), str(dest),
    ])
    for p in tmp.iterdir():
        p.unlink()
    tmp.rmdir()


def trim_hold(src: Path, dest: Path, start: float, take: float, hold: float) -> None:
    """Take [start, start+take) from src, then freeze the last frame for hold seconds."""
    n_take = frames(take)
    n_hold = frames(hold)
    dur_take = n_take / FPS
    start = snap(start)
    vf = f"trim=start={start}:duration={dur_take},setpts=PTS-STARTPTS,fps={FPS}"
    if n_hold > 0:
        vf += f",tpad=stop_mode=clone:stop_duration={n_hold / FPS}"
    run([
        "ffmpeg", "-y", "-loglevel", "error", "-i", str(src),
        "-vf", vf, "-an",
        "-c:v", "libx264", "-crf", "18", "-preset", "veryfast",
        "-pix_fmt", "yuv420p", "-r", str(FPS), str(dest),
    ])


def concat(paths: list[Path], dest: Path) -> None:
    lst = dest.with_suffix(".txt")
    lst.write_text("".join(f"file '{p}'\n" for p in paths))
    run([
        "ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0",
        "-i", str(lst), "-c:v", "libx264", "-crf", "18", "-preset", "medium",
        "-pix_fmt", "yuv420p", "-r", str(FPS), str(dest),
    ])


def place_timeline(report: list[dict], lines: list[dict]) -> tuple[list[dict], dict, float]:
    """Return updated lines (with start/end), shot durations, total duration."""
    dur = {r["id"]: r["dur"] for r in report}
    meta = {L["id"]: L for L in lines}

    def gap_after(i: int, default: float = 0.22) -> float:
        return float(meta[i].get("pause_after", default))

    # --- s1: trim the empty head, keep the FAILED hashes, hold the last frame ---
    # footage 4.0 to 22.0 (18s) of original s1.mp4
    s1_src_start = 4.0
    s1_take = 17.5  # stop at original 21.5, before the Session 2 heading and fade
    # line 1 starts 1.00s into the shot (footage 5.00: three docs visible)
    t = 0.0
    shot_origin = {}
    # we build global times after composing each shot with its internal line times

    # s1 internal:
    l1_at = 1.00
    l1_end = l1_at + dur[1]
    # line 2 should end near footage 21.1 (shot time 17.1) so "gone" hits FAILED
    l2_end_target = 21.1 - s1_src_start  # 17.1
    l2_at = l2_end_target - dur[2]
    if l2_at < l1_end + 0.45:
        l2_at = l1_end + 0.45
    l2_end = l2_at + dur[2]
    l3_at = l2_end + gap_after(2, 0.65)
    l3_end = l3_at + dur[3]
    s1_hold = max(0.8, l3_end + 0.45 - s1_take)
    s1_dur = s1_take + s1_hold
    # if line 3 ends after footage ends, that's what the hold is for

    # s2 problem card
    s2_lead = 0.25
    l4_at = s2_lead
    l4_end = l4_at + dur[4]
    l5_at = l4_end + 0.22
    l5_end = l5_at + dur[5]
    s2_dur = l5_end + gap_after(5, 0.40)

    # s3 title: give the card a moment to land
    s3_lead = 0.85
    l6_at = s3_lead
    l6_end = l6_at + dur[6]
    s3_dur = l6_end + gap_after(6, 0.55)

    # s4a graveyard pan, hold the headstones at the end
    s4a_lead = 0.20
    l7_at = s4a_lead
    l7_end = l7_at + dur[7]
    s4a_dur = l7_end + gap_after(7, 0.65)

    # s4b manifest detail, short
    s4b_lead = 0.20
    l8_at = s4b_lead
    l8_end = l8_at + dur[8]
    s4b_dur = max(4.2, l8_end + gap_after(8, 0.40))

    # s5 session 2: existing clip starts with session-2 heading
    # line 9 starts 0.30, ends ~9.94, "Watch the calls" lands as tools appear (~10s)
    s5_take = 24.0
    l9_at = 0.30
    l9_end = l9_at + dur[9]
    l10_at = l9_end + 0.20
    l10_end = l10_at + dur[10]
    l11_at = l10_end + gap_after(10, 0.35)
    l11_end = l11_at + dur[11]
    s5_hold = max(0.6, l11_end + 0.40 - s5_take)
    s5_dur = s5_take + s5_hold

    # s6 raise clip, 20s
    s6_src = 20.0
    l12_at = 0.30
    l12_end = l12_at + dur[12]
    s6_dur = max(s6_src, l12_end + gap_after(12, 0.40))
    # if narration ends before 20s, keep the full raise result
    s6_dur = min(s6_dur, 20.0) if l12_end + 0.40 <= 20.0 else s6_dur
    if s6_dur > 20.0:
        # shouldn't happen; hold last frame if it does
        pass

    # s7 results
    s7_lead = 0.25
    l13_at = s7_lead
    l13_end = l13_at + dur[13]
    l14_at = l13_end + 0.22
    l14_end = l14_at + dur[14]
    l15_at = l14_end + 0.22
    l15_end = l15_at + dur[15]
    s7_dur = l15_end + gap_after(15, 0.40)

    # s8 kiro
    s8_lead = 0.25
    l16_at = s8_lead
    l16_end = l16_at + dur[16]
    s8_dur = l16_end + gap_after(16, 0.45)

    # s9 end
    s9_lead = 0.30
    l17_at = s9_lead
    l17_end = l17_at + dur[17]
    s9_dur = l17_end + 0.80

    shots = [
        ("s1", s1_dur),
        ("s2", s2_dur),
        ("s3", s3_dur),
        ("s4a", s4a_dur),
        ("s4b", s4b_dur),
        ("s5", s5_dur),
        ("s6", s6_dur),
        ("s7", s7_dur),
        ("s8", s8_dur),
        ("s9", s9_dur),
    ]
    # snap shot durations
    shots = [(n, snap(d)) for n, d in shots]
    total = sum(d for _, d in shots)

    # If over 164.8s, shrink only holds on s4b/s3/s9/s8, never speech.
    cap = 164.8
    if total > cap:
        overflow = total - cap
        # s4b extra beyond speech
        extras = {
            "s4b": max(0.0, s4b_dur - (l8_end + 0.25)),
            "s3": max(0.0, s3_lead - 0.30) + max(0.0, (s3_dur - (l6_end + 0.35))),
            "s9": max(0.0, 0.80 - 0.50),
            "s8": max(0.0, s8_dur - (l16_end + 0.30)),
            "s2": max(0.0, s2_dur - (l5_end + 0.25)),
        }
        # apply cuts
        shot_map = dict(shots)
        for name, extra in extras.items():
            cut = min(extra, overflow)
            if cut <= 0:
                continue
            shot_map[name] = snap(shot_map[name] - cut)
            overflow -= cut
            if overflow <= 0.001:
                break
        shots = list(shot_map.items()) if False else [(n, shot_map[n]) for n, _ in shots]
        total = sum(d for _, d in shots)

    # global line starts
    origin = 0.0
    origins = {}
    for name, d in shots:
        origins[name] = origin
        origin += d
    total = origin

    placements = {
        1: ("s1", l1_at),
        2: ("s1", l2_at),
        3: ("s1", l3_at),
        4: ("s2", l4_at),
        5: ("s2", l5_at),
        6: ("s3", l6_at),
        7: ("s4a", l7_at),
        8: ("s4b", l8_at),
        9: ("s5", l9_at),
        10: ("s5", l10_at),
        11: ("s5", l11_at),
        12: ("s6", l12_at),
        13: ("s7", l13_at),
        14: ("s7", l14_at),
        15: ("s7", l15_at),
        16: ("s8", l16_at),
        17: ("s9", l17_at),
    }
    out_lines = []
    for L in lines:
        shot, at = placements[L["id"]]
        start = snap(origins[shot] + at)
        end = snap(start + dur[L["id"]])
        rec = dict(L)
        rec["start"] = start
        rec["end"] = end
        out_lines.append(rec)

    shot_info = {
        "s1": {"dur": dict(shots)["s1"], "src_start": s1_src_start, "take": s1_take, "hold": snap(s1_hold)},
        "s2": {"dur": dict(shots)["s2"]},
        "s3": {"dur": dict(shots)["s3"]},
        "s4a": {"dur": dict(shots)["s4a"]},
        "s4b": {"dur": dict(shots)["s4b"]},
        "s5": {"dur": dict(shots)["s5"], "take": s5_take, "hold": snap(s5_hold)},
        "s6": {"dur": dict(shots)["s6"]},
        "s7": {"dur": dict(shots)["s7"]},
        "s8": {"dur": dict(shots)["s8"]},
        "s9": {"dur": dict(shots)["s9"]},
        "total": total,
        "origins": origins,
    }
    return out_lines, shot_info, total


def main() -> None:
    OUTDIR.mkdir(parents=True, exist_ok=True)
    lines = json.loads((BUILD / "narration_lines_v2.json").read_text())
    report = json.loads(Path("/tmp/narration-kokoro-v2/report.json").read_text())
    out_lines, info, total = place_timeline(report, lines)
    print("total", round(total, 3), "cap 165")
    for L in out_lines:
        print(f"  L{L['id']:02d} {L['start']:7.3f}-{L['end']:7.3f}  {L['shot']}  {L['text'][:60]}")
    print("shots", {k: v for k, v in info.items() if k != "origins"})
    if total > 165.01:
        raise SystemExit(f"timeline {total:.3f}s exceeds 2:45")

    (BUILD / "narration_lines_v2.json").write_text(json.dumps(out_lines, indent=2) + "\n")
    (OUTDIR / "shot_info.json").write_text(json.dumps(info, indent=2) + "\n")

    # build clips
    s = info
    print("building s1...")
    trim_hold(BUILD / "s1.mp4", OUTDIR / "s1.mp4", s["s1"]["src_start"], s["s1"]["take"], s["s1"]["hold"])
    print("building s2...")
    still_zoom(BUILD / "c2-problem.png", OUTDIR / "s2.mp4", s["s2"]["dur"], 1.0, 1.05)
    print("building s3...")
    still_zoom(BUILD / "c3-title.png", OUTDIR / "s3.mp4", s["s3"]["dur"], 1.0, 1.06)
    print("building s4a...")
    # pan to the headstones and hold so "not protected, in red" is visible
    pan_screenshot(
        IMG / "03-live-graveyard.png",
        OUTDIR / "s4a.mp4",
        s["s4a"]["dur"],
        y0=0.0,
        y1=1.0,
        fit_width=1680,
        hold_end=4.0,
    )
    print("building s4b...")
    # start at captured-files (about 0.28) and ease toward counts/skipped
    pan_screenshot(
        IMG / "04-live-grave-detail.png",
        OUTDIR / "s4b.mp4",
        s["s4b"]["dur"],
        y0=0.28,
        y1=0.55,
        fit_width=1680,
        hold_end=1.0,
    )
    print("building s5...")
    trim_hold(BUILD / "s5.mp4", OUTDIR / "s5.mp4", 0.0, s["s5"]["take"], s["s5"]["hold"])
    print("building s6...")
    # use the raise capture, pad if needed
    s6d = s["s6"]["dur"]
    if s6d <= 20.001:
        run([
            "ffmpeg", "-y", "-loglevel", "error",
            "-i", str(ROOT / "raw/crypt-raise-flow.mp4"),
            "-t", f"{s6d:.4f}",
            "-an", "-c:v", "libx264", "-crf", "18", "-preset", "veryfast",
            "-pix_fmt", "yuv420p", "-r", str(FPS), str(OUTDIR / "s6.mp4"),
        ])
    else:
        trim_hold(ROOT / "raw/crypt-raise-flow.mp4", OUTDIR / "s6.mp4", 0.0, 20.0, s6d - 20.0)
    print("building s7...")
    still_zoom(BUILD / "c7-results.png", OUTDIR / "s7.mp4", s["s7"]["dur"], 1.0, 1.04)
    print("building s8...")
    still_zoom(BUILD / "c8-kiro.png", OUTDIR / "s8.mp4", s["s8"]["dur"], 1.0, 1.04)
    print("building s9...")
    still_zoom(BUILD / "c9-end.png", OUTDIR / "s9.mp4", s["s9"]["dur"], 1.0, 1.05)

    print("concat...")
    parts = [OUTDIR / f"{n}.mp4" for n, _ in [
        ("s1", 0), ("s2", 0), ("s3", 0), ("s4a", 0), ("s4b", 0),
        ("s5", 0), ("s6", 0), ("s7", 0), ("s8", 0), ("s9", 0),
    ]]
    concat(parts, OUTDIR / "concat.mp4")
    # also write list
    (OUTDIR / "list.txt").write_text("".join(f"file '{p.name}'\n" for p in parts))
    probe = subprocess.check_output([
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=nw=1:nk=1", str(OUTDIR / "concat.mp4"),
    ], text=True).strip()
    print("concat duration", probe, "planned", total)


if __name__ == "__main__":
    main()
