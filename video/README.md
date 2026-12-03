# Reliquary video build

The finished file lives outside this repo, at `/workspace/kiroween/video/final_v1.mp4` (2:32, 1920x1080). This folder has the scripts that made it. Large media is gitignored.

## Narration

Voice: Kokoro-82M, `am_michael` (American English, male).
License: the Kokoro-82M model and bundled voices are Apache-2.0 (https://huggingface.co/hexgrad/Kokoro-82M). The `kokoro-onnx` wrapper is MIT.
The ambient bed under the voice is an original quiet pad generated in `mix_final.py`, not a third-party track.

Technical terms are respelled only for the synthesizer (SHA-256, MCP, rm -rf). Captions keep the normal spelling.

## How to rebuild the voice track

1. Download the FP16 model and voices (Apache-2.0) from the kokoro-onnx v1.0 release:
   - `kokoro-v1.0.fp16.onnx`
   - `voices-v1.0.bin`
2. `uv venv` and install `kokoro-onnx`, `soundfile`, `misaki[en]`, `onnxruntime`.
3. Generate line WAVs:

```
python build/tts_kokoro.py \
  --lines build/narration_lines.json \
  --out /tmp/narration-kokoro \
  --model /path/to/kokoro-v1.0.fp16.onnx \
  --voices /path/to/voices-v1.0.bin \
  --voice am_michael
```

4. Mix and write captions:

```
python build/mix_final.py \
  --lines build/narration_lines.json \
  --wav-dir /tmp/narration-kokoro \
  --out /tmp/narration_pre_norm.wav \
  --srt build/final_captions.srt \
  --duration 152
```

5. Loudness, about -16 LUFS, true peak under -1.5 dBFS, then mux onto `concat.mp4` (the silent picture cut) and burn in `final_captions.srt`. See `build/make_final.sh`.

`tts_gemini.py` is a leftover experiment (Gemini TTS, key from the environment only). It was not used for the finished track.
