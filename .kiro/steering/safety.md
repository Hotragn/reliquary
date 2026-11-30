---
inclusion: always
---

# Safety

Reliquary handles user data that may exist nowhere else. These rules are not negotiable.

- Restore never overwrites an existing file by default. A target that exists is refused and recorded as refused in the manifest.
- Overwriting needs an explicit flag, and the existing file is captured into the store before it is replaced.
- Never delete anything from the store except in `prune`. Restore, hook, MCP and dashboard code paths must not remove blobs or manifests.
- `prune` must preview by default and need an explicit confirm flag to delete.
- Never print file contents in logs, errors, manifests, CLI output, MCP output or the dashboard. Paths, sizes and hashes are fine.
- Restore only to paths inside the recorded workspace. Reject path traversal and symlink escapes.
- Verify every restored file with SHA-256 and write the true or false result back to the manifest.
- Store directories are mode 0700. Do not widen permissions.
- Never commit secrets. Do not put `.env` files, tokens or real captured user data in the repo, tests, fixtures or docs. Use synthetic data in tests.
- Never run destructive commands against the real working tree in tests or evals. Use temp directories and temp git repos.
- No em dashes and no en dashes in any prose: code comments, docstrings, docs, README, UI text, commit messages, steering files. Use commas, periods, colons or a plain hyphen.
