#!/usr/bin/env bash
# Mux a mixed narration WAV onto the silent picture cut and burn captions.
# Usage: make_final.sh <narration_pre_norm.wav> <concat.mp4> <captions.srt> <out.mp4>
set -euo pipefail
pre=${1:?narration wav}
picture=${2:?concat mp4}
srt=${3:?captions srt}
out=${4:?output mp4}
tmp=$(mktemp --suffix=.wav)
# Pass 1: measure
json=$(ffmpeg -y -i "$pre" -af loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json -f null - 2>&1 | python3 -c "import sys,re; t=sys.stdin.read(); m=re.search(r'\{[^{}]*input_i[^{}]*\}',t); print(m.group(0) if m else '')")
I=$(python3 -c "import json,sys; d=json.loads(sys.argv[1]); print(d['input_i'])" "$json")
LRA=$(python3 -c "import json,sys; d=json.loads(sys.argv[1]); print(d['input_lra'])" "$json")
TP=$(python3 -c "import json,sys; d=json.loads(sys.argv[1]); print(d['input_tp'])" "$json")
TH=$(python3 -c "import json,sys; d=json.loads(sys.argv[1]); print(d['input_thresh'])" "$json")
OFF=$(python3 -c "import json,sys; d=json.loads(sys.argv[1]); print(d['target_offset'])" "$json")
ffmpeg -y -loglevel error -i "$pre" -af "loudnorm=I=-16:TP=-1.5:LRA=11:measured_I=$I:measured_LRA=$LRA:measured_TP=$TP:measured_thresh=$TH:offset=$OFF:linear=true" "$tmp"
ffmpeg -y -loglevel error -i "$picture" -i "$tmp" -map 0:v:0 -map 1:a:0 \
  -vf "subtitles=${srt}:force_style='FontName=Patrick Hand,FontSize=17,PrimaryColour=&H00E6EEF2,OutlineColour=&H00101010,BorderStyle=3,BackColour=&H90000000,Outline=1,Shadow=0,MarginV=36'" \
  -c:v libx264 -crf 19 -preset medium -c:a aac -b:a 192k -ac 2 -ar 48000 \
  -shortest -movflags +faststart "$out"
rm -f "$tmp"
echo "wrote $out"
