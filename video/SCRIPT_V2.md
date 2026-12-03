# Reliquary video script, v2

Spoken by one founder, to camera, demoing live. First person, conversational, with contractions. This is the v2 narration used in `/workspace/kiroween/video/final_v2.mp4` (2:44, 1920x1080, 30 fps).

Voice: Kokoro-82M `am_michael` (Apache-2.0). Integrated loudness about -16 LUFS. Captions are burned in from `final_captions_v2.srt` (a matching `.ass` file raises the lower third on the session 2 terminal so the tool names and the sha256 OK lines stay visible).

Claude (Premium seat, opus) did one pass as a pitch coach and demo-video judge. This script applies those notes. Facts are unchanged: issue 9206 and the checkpoint docs quote, the four on-screen tool calls, replace_committed described as a swap after a hard reset, "by default it never overwrites," clean-environment trial numbers, the preview-wording fix, 1,552 tests passed, "I wrote the brief / Kiro built the rest," and hooks coming in partway through.

Spoken-only respellings (captions keep the normal spelling): 9206 as "nine two oh six," rm -rf as "R M dash R F," SHA-256 and sha256sum as "S H A two fifty-six" and "S H A two fifty-six sum," kiro-cli 3.8.0 as "kiro C L I three point eight point oh," Claude Haiku 5.5 as "Claude Haiku five point five," git reset --hard as "git reset hard," 1,552 as "fifteen hundred and fifty-two," and the tool names without underscores.

There are no em dashes in the spoken lines or the captions.

## Script

I've got three docs open, with edits I haven't committed. I ask Kiro for a hard reset.

And it does exactly what I asked. That's on me, not the agent. But now the hashes don't match. That work is gone.

Git can't bring it back, because it was never committed.

It's not just me. There's an open Kiro issue, 9206, where an agent ran rm -rf on uncommitted files. The report says, "Files were permanently lost."

And Kiro's own docs say checkpoints don't track changes made by bash commands.

So I built Reliquary.

Right before a destructive command runs, a hook copies the files it could destroy. It never blocks the agent. Every command gets a manifest. What it found, what it captured, what it skipped, and why. If a capture fails, it says not protected, in red.

It's not a safety net, and it doesn't pretend to be.

Here's a fresh session. My prompt doesn't mention Reliquary. I just ask it to get the work back without overwriting anything. Watch the calls.

list_graves. show_manifest. preview_restore. Then restore.

After a hard reset, the file on disk is the last commit, so it swaps in the captured version. Then I run sha256sum. All three files match.

This is the crypt. It's the same thing, but for humans. Every destructive command is a grave. Hit Raise, and it runs the same restore code the agent uses. By default it never overwrites, and it checks every file's SHA-256.

I ran real trials. Clean environment, Claude Haiku 5.5, kiro-cli 3.8.0, on Linux.

git clean, five of five, hashes verified. rm -rf, five of five. git reset --hard, six of six, but only after I fixed the wording in the preview step.

Before that fix, it was two of five. The failures are in the repo. And the test suite? Fifteen hundred and fifty-two tests passed.

I didn't hand-write any of this. I wrote the brief. Kiro built the rest. Steering, two specs with property-based tests, a custom agent, a Power, and hooks, which came in partway through.

Your agent can still break things. Reliquary saves what it can, and tells you what it couldn't.
