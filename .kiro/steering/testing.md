---
inclusion: fileMatch
fileMatchPattern: "tests/**"
---

# Testing

- Use pytest and hypothesis. Tests run offline, without kiro-cli, with `RELIQUARY_HOME` and the work tree in `tmp_path`.
- Use synthetic file names and contents only. Never touch the real home directory or the real repo.

## Property-based tests (hypothesis)

Snapshot and restore round trip:
- For any generated set of files (names, nested dirs, binary and empty contents), snapshot, delete the originals, restore, and assert every restored file has identical bytes and the manifest records `verified: true` for each.
- A corrupted blob must yield `verified: false` and never report success.

No-overwrite invariants:
- For any pre-existing target with arbitrary content, a default restore leaves that file byte-identical and lists it as refused.
- With the overwrite flag, the old file is captured in the store first, and its bytes can be restored afterward.
- Restore is idempotent: running it twice never changes bytes written by the first run.
- Paths that escape the workspace (`..`, absolute, symlinks) are refused.

Other invariants:
- `detect.py` never raises on arbitrary text input.
- The hook entry point never raises and exits 0 on arbitrary stdin. On failure it writes a `NOT_PROTECTED` manifest.
- Status honesty: any skipped or failed file means the status is not fully protected, and the reason is present.
- Nothing outside `prune` removes store entries.

## Example-based tests

- One test per documented destructive pattern: `git clean` (-f, -d, -x), `git reset --hard`, `git checkout -- <paths>` and `git checkout .`, `git restore`, `git stash -u`, `rm` (-r, -f), `mv` onto an existing path, `> file` truncation, `find ... -delete`. Docs may claim only patterns that have a passing test here.
- Add a hook timing test against a small temp repo with a budget near 300 ms. Mark it so it can be skipped on slow CI.
