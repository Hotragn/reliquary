---
inclusion: always
---

# Structure

Proposed layout. Keep modules small and one-purpose.

```
src/reliquary/
  __init__.py
  hook.py          PreToolUse entry point. Never raises, always exits 0.
  detect.py        Parse shell commands, match destructive patterns, resolve targets.
  store.py         Store location, 0700 dirs, content-addressed blobs, size caps, prune.
  manifest.py      Manifest schema, status (PROTECTED, PARTIAL, NOT_PROTECTED), atomic read and write.
  restore.py       Preview and restore, no-overwrite default, SHA-256 verify, write back to manifest.
  mcp_server.py    Stdio MCP server. Thin wrapper over manifest.py and restore.py.
  cli.py           install, list, show, restore, crypt, prune.
  crypt/           Local dashboard ("the crypt"), served on localhost.
    server.py      http.server handlers. Calls restore.py for Raise.
    static/        HTML, CSS, JS. No build step, no CDN.
tests/             pytest and hypothesis. Mirrors src/reliquary/ by module.
eval/              Real kiro-cli 3.8.0 trial scripts and recorded results. Not part of the package.
power/             Kiro Power (Agent Plugins format): plugin.json, mcp.json, skills/.
docs/              BRIEF.md and user docs.
pyproject.toml
README.md
```

## Rules

- Dependency direction: `cli`, `mcp_server`, `crypt` depend on `restore`, `manifest`, `store`. `hook` depends on `detect`, `store`, `manifest`. Nothing imports `cli`, `hook` or `crypt`.
- Restore logic exists only in `restore.py`. Do not duplicate it in the MCP server, CLI or dashboard.
- `detect.py` is pure: no filesystem writes. This keeps it easy to test with hypothesis.
- One test module per source module, named `tests/test_<module>.py`.
- Keep `eval/` results separate from tests. Tests must run offline and without kiro-cli.
