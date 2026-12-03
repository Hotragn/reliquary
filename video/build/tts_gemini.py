#!/usr/bin/env python3
"""Generate one WAV per narration line with Gemini TTS.

Reads GEMINI_API_KEY from the environment. Never prints or writes the key.
Default model: gemini-3.8-flash-tts, voice Charon.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import wave
from pathlib import Path

DEFAULT_MODEL = "gemini-3.8-flash-tts"
FALLBACK_MODEL = "gemini-2.5-flash-preview-tts"
DEFAULT_VOICE = "Charon"


def _request(model: str, text: str, voice: str, key: str, timeout: int = 120) -> tuple[bytes, str]:
    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"{model}:generateContent?key={key}"
    )
    payload = {
        "contents": [{"parts": [{"text": text}]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {
                "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}
            },
        },
    }
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST")
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"{model} HTTP {exc.code}: {exc.read()[:300]!r}") from exc
    for part in data["candidates"][0]["content"]["parts"]:
        blob = part.get("inlineData") or part.get("inline_data")
        if blob:
            raw = base64.b64decode(blob["data"])
            mime = blob.get("mimeType") or blob.get("mime_type") or ""
            return raw, mime
    raise RuntimeError(f"{model} returned no audio")


def write_wav(path: Path, raw: bytes, mime: str) -> float:
    if raw[:4] == b"RIFF":
        path.write_bytes(raw)
        with wave.open(str(path)) as w:
            return w.getnframes() / float(w.getframerate())
    sr = 24000
    m = re.search(r"rate=(\d+)", mime)
    if m:
        sr = int(m.group(1))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(raw)
    return len(raw) / (sr * 2)


def synthesize(text: str, path: Path, key: str, voice: str, model: str, fallback: str) -> tuple[float, str]:
    last_err = None
    for candidate in (model, fallback):
        for attempt in range(3):
            try:
                raw, mime = _request(candidate, text, voice, key)
                dur = write_wav(path, raw, mime)
                return dur, candidate
            except RuntimeError as exc:
                last_err = exc
                time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"failed to synthesize {path.name}: {last_err}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--lines", type=Path, default=Path("narration_lines.json"))
    ap.add_argument("--out", type=Path, default=Path("tts/lines"))
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--fallback", default=FALLBACK_MODEL)
    ap.add_argument("--voice", default=DEFAULT_VOICE)
    args = ap.parse_args()
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        print("GEMINI_API_KEY is not set", file=sys.stderr)
        return 2
    lines = json.loads(args.lines.read_text())
    args.out.mkdir(parents=True, exist_ok=True)
    report = []
    for line in lines:
        path = args.out / f"{line['id']:02d}.wav"
        window = line["end"] - line["start"]
        dur, model = synthesize(line["text"], path, key, args.voice, args.model, args.fallback)
        slack = window - dur
        flag = "OK" if slack >= 0.20 else ("TIGHT" if slack >= 0 else "OVER")
        rec = {"id": line["id"], "dur": round(dur, 3), "window": window, "slack": round(slack, 3), "model": model, "flag": flag, "file": str(path)}
        report.append(rec)
        print(f"line {line['id']:2d}  {dur:5.2f}s / {window:4.1f}s  slack {slack:+5.2f}  {flag}  {model}")
        time.sleep(0.3)
    (args.out / "report.json").write_text(json.dumps(report, indent=2))
    overs = [r for r in report if r["flag"] == "OVER"]
    return 1 if overs else 0


if __name__ == "__main__":
    sys.exit(main())
