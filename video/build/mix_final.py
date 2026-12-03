#!/usr/bin/env python3
"""Place line WAVs onto a timeline, add a quiet original ambient bed, write a mix.

Does not normalize loudness; run ffmpeg loudnorm on the output afterwards.
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import numpy as np
import soundfile as sf


def load_mono(path: Path, sr: int) -> np.ndarray:
    data, file_sr = sf.read(str(path), dtype="float32", always_2d=False)
    if data.ndim == 2:
        data = data.mean(axis=1)
    if file_sr != sr:
        # linear resample is fine for a few percent; Kokoro is 24 kHz, target 48 kHz
        n_out = int(round(len(data) * sr / file_sr))
        x = np.linspace(0.0, 1.0, len(data), endpoint=False)
        y = np.linspace(0.0, 1.0, n_out, endpoint=False)
        data = np.interp(y, x, data).astype(np.float32)
    return data


def ambient_bed(n: int, sr: int) -> np.ndarray:
    """A very quiet original low pad. Brownish noise plus two slow sines."""
    rng = np.random.default_rng(20261202)
    # Voss-like brown noise
    white = rng.standard_normal(n).astype(np.float32)
    brown = np.cumsum(white)
    brown /= max(1e-6, np.max(np.abs(brown)))
    t = np.arange(n, dtype=np.float32) / sr
    pad = 0.45 * brown
    pad += 0.35 * np.sin(2 * math.pi * 49.0 * t) * (0.7 + 0.3 * np.sin(2 * math.pi * 0.07 * t))
    pad += 0.25 * np.sin(2 * math.pi * 73.5 * t) * (0.7 + 0.3 * np.sin(2 * math.pi * 0.05 * t + 1.2))
    # gentle lowpass
    alpha = 0.02
    out = np.zeros_like(pad)
    acc = 0.0
    for i, x in enumerate(pad):
        acc = acc + alpha * (x - acc)
        out[i] = acc
    peak = np.max(np.abs(out)) or 1.0
    return (out / peak * 0.04).astype(np.float32)  # around -28 dBFS peak, very quiet


def write_srt(lines: list[dict], path: Path) -> None:
    def ts(s: float) -> str:
        ms = int(round(s * 1000))
        h, ms = divmod(ms, 3600000)
        m, ms = divmod(ms, 60000)
        sec, ms = divmod(ms, 1000)
        return f"{h:02d}:{m:02d}:{sec:02d},{ms:03d}"

    chunks = []
    for i, line in enumerate(lines, 1):
        cap = line.get("caption") or line["text"]
        chunks.append(f"{i}\n{ts(line['start'])} --> {ts(line['end'])}\n{cap}\n")
    path.write_text("\n".join(chunks) + "\n")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--lines", type=Path, required=True)
    ap.add_argument("--wav-dir", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--srt", type=Path, required=True)
    ap.add_argument("--sr", type=int, default=48000)
    ap.add_argument("--lead", type=float, default=0.12)
    ap.add_argument("--duration", type=float, default=152.0)
    ap.add_argument("--no-bed", action="store_true")
    args = ap.parse_args()

    lines = json.loads(args.lines.read_text())
    n = int(round(args.duration * args.sr))
    speech = np.zeros(n, dtype=np.float32)
    for line in lines:
        wav = load_mono(args.wav_dir / f"{line['id']:02d}.wav", args.sr)
        start = int(round((line["start"] + args.lead) * args.sr))
        end = min(n, start + len(wav))
        speech[start:end] += wav[: end - start]

    if args.no_bed:
        mix = speech
    else:
        bed = ambient_bed(n, args.sr)
        # light ducking: reduce the bed where speech is present
        hop = int(args.sr * 0.02)
        envelope = np.zeros(n, dtype=np.float32)
        for i in range(0, n, hop):
            chunk = speech[i : i + hop]
            rms = float(np.sqrt(np.mean(chunk * chunk))) if len(chunk) else 0.0
            envelope[i : i + hop] = rms
        # smooth
        kernel = int(args.sr * 0.15)
        if kernel % 2 == 0:
            kernel += 1
        pad = kernel // 2
        env_pad = np.pad(envelope, (pad, pad), mode="edge")
        c = np.cumsum(env_pad)
        smoothed = (c[kernel:] - c[:-kernel]) / kernel
        smoothed = np.resize(smoothed, n)
        duck = 1.0 - 0.75 * np.clip(smoothed / 0.05, 0.0, 1.0)
        mix = speech + bed * duck.astype(np.float32)

    peak = float(np.max(np.abs(mix))) or 1.0
    if peak > 0.95:
        mix = mix * (0.95 / peak)
    stereo = np.column_stack([mix, mix])
    args.out.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(args.out), stereo, args.sr, subtype="PCM_16")
    write_srt(lines, args.srt)
    print(f"wrote {args.out} duration={n/args.sr:.3f}s peak={peak:.3f}")
    print(f"wrote {args.srt}")


if __name__ == "__main__":
    main()
