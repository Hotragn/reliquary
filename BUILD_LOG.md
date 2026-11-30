# Build log

How Reliquary was built, and which Kiro feature did what. Times are America/Detroit (ET). Kiro CLI 3.8.0 (V3) unless noted. Raw Kiro session logs are in `build-logs/`.

## Mon Nov 30 2026

- 16:30. Human input: wrote `docs/BRIEF.md` (problem, scope, honest-claims rules, out of scope). This is the only product text written by hand before Kiro started.
- 16:32. **Steering, Kiro CLI headless, claude-sonnet-5.5.** Kiro read the brief and wrote `.kiro/steering/` `product.md`, `tech.md`, `structure.md`, `safety.md` (all `inclusion: always`) and `testing.md` (`fileMatch` on `tests/**`). It added rules of its own that we kept: restore stays inside the workspace, prune previews first, atomic manifest writes. Log: `build-logs/20261130-1632-steering.log`.
- 16:36. **Spec mode, `/spec new reliquary-core`, Requirements-first feature spec, claude-sonnet-5.5.** Kiro's spec subagent wrote `requirements.md` (EARS acceptance criteria, about 400 lines). Review feedback sent back through the spec flow:
  - zero-candidate events get their own `NOTHING_AT_RISK` status, not `PROTECTED`
  - the real hook stdin shape on 3.8.0 (`execute_bash`, `tool_input.command`, leading `cd <dir> &&`)
  - per-file restore outcomes (`restored_verified`, `restored_hash_mismatch`, `refused_exists`, `not_requested`, `failed`)
- 16:45. **Spec design phase.** Kiro wrote `design.md`.
