# Reliquary video build

The finished files live outside this repo:

- `final_v3.mp4` (2:44, 1920x1080), current cut: same as v2 except the test count, now 1,694 (narration line and results card re-rendered)
- `final_v2.mp4` (2:44, 1920x1080), previous cut, says 1,552 tests
- `final_v1.mp4` (2:32, 1920x1080), earlier cut

This folder has the scripts and captions that made them. Large media is gitignored.

## Narration

Voice: Kokoro-82M, `am_michael` (American English, male).
License: the Kokoro-82M model and bundled voices are Apache-2.0 (https://huggingface.co/hexgrad/Kokoro-82M). The `kokoro-onnx` wrapper is MIT.
The ambient bed under the voice is an original quiet pad generated in `mix_final.py`, not a third-party track.

v2 is a founder-style read (first person, conversational). The full script is in `SCRIPT_V2.md`. Technical terms are respelled only for the synthesizer. Captions keep the normal spelling.

## How to rebuild the v2 voice track and picture

1. Download the FP16 model and voices (Apache-2.0) from the kokoro-onnx v1.0 release:
   - `kokoro-v1.0.fp16.onnx`
   - `voices-v1.0.bin`
2. `uv venv` and install `kokoro-onnx`, `soundfile`, `misaki[en]`, `onnxruntime`.
3. Generate line WAVs at natural speed:

```
python build/tts_kokoro.py \
  --lines build/narration_lines_v2.json \
  --out /tmp/narration-kokoro-v2 \
  --model /path/to/kokoro-v1.0.fp16.onnx \
  --voices /path/to/voices-v1.0.bin \
  --voice am_michael \
  --natural
```

4. Re-time and build the silent picture cut (needs the rendered cards, the session clips, the Raise capture, and the crypt screenshots):

```
python build/make_picture_v2.py
```

5. Mix and write captions, then loudnorm to about -16 LUFS and mux. See `build/make_final.sh`. Burn `final_captions_v2.ass` if you want the session 2 captions raised so the tool names and sha256 OK lines stay visible.

`tts_gemini.py` is a leftover experiment (Gemini TTS, key from the environment only). It was not used for the finished track.
