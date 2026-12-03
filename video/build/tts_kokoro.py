#!/usr/bin/env python3
"""Generate one WAV per narration line with Kokoro-82M (ONNX).

Model and voices are Apache-2.0 (hexgrad/Kokoro-82M). Wrapper is MIT.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import soundfile as sf
from kokoro_onnx import Kokoro

# Spoken-only respellings so technical terms come out clearly.
RESPELL = {
    "SHA-256": "S H A two fifty-six",
    "sha256sum": "S H A two fifty-six sum",
    "MCP": "M C P",
    "rm -rf": "R M dash R F",
    "NOT PROTECTED": "not protected",
    "list_graves": "list graves",
    "show_manifest": "show manifest",
    "preview_restore": "preview restore",
    "kiro-cli": "kiro C L I",
    "3.8.0": "three point eight point oh",
    "5.5": "five point five",
    "9206": "nine two oh six",
    "git reset --hard": "git reset hard",
}


def spoken(text: str) -> str:
    out = text
    for src, dst in RESPELL.items():
        out = out.replace(src, dst)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--lines", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--model", type=Path, required=True)
    ap.add_argument("--voices", type=Path, required=True)
    ap.add_argument("--voice", default="am_michael")
    ap.add_argument("--lang", default="en-us")
    ap.add_argument("--headroom", type=float, default=0.55, help="seconds left unused in each window")
    ap.add_argument("--max-speed", type=float, default=1.15)
    ap.add_argument("--natural", action="store_true", help="keep speed at 1.0 and ignore windows")
    args = ap.parse_args()

    kokoro = Kokoro(str(args.model), str(args.voices))
    lines = json.loads(args.lines.read_text())
    args.out.mkdir(parents=True, exist_ok=True)
    report = []
    for line in lines:
        text = spoken(line["text"])
        window = line["end"] - line["start"]
        target = max(1.0, window - args.headroom)
        samples, sr = kokoro.create(text, voice=args.voice, speed=1.0, lang=args.lang)
        dur = len(samples) / sr
        speed = 1.0
        if (not args.natural) and dur > target:
            speed = min(args.max_speed, dur / target)
            samples, sr = kokoro.create(text, voice=args.voice, speed=speed, lang=args.lang)
            dur = len(samples) / sr
        # peak-normalize to -1 dBFS without clipping
        peak = float(np.max(np.abs(samples))) or 1.0
        samples = samples * (10 ** (-1 / 20) / peak)
        path = args.out / f"{line['id']:02d}.wav"
        sf.write(path, samples, sr)
        slack = window - dur
        flag = "OK" if slack >= 0.20 else ("TIGHT" if slack >= 0 else "OVER")
        rec = {
            "id": line["id"],
            "dur": round(dur, 3),
            "window": window,
            "slack": round(slack, 3),
            "speed": round(speed, 3),
            "voice": args.voice,
            "flag": flag,
            "file": str(path),
            "spoken": text,
        }
        report.append(rec)
        print(f"line {line['id']:2d}  {dur:5.2f}s / {window:4.1f}s  speed {speed:4.2f}  slack {slack:+5.2f}  {flag}")
    (args.out / "report.json").write_text(json.dumps(report, indent=2))
    return 1 if any(r["flag"] == "OVER" for r in report) else 0


if __name__ == "__main__":
    sys.exit(main())
