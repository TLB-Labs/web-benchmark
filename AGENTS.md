## Agent skills

### Issue tracker

Issues and specs live in this repo's GitHub Issues, via the `gh` CLI. See `docs/agents/issue-tracker.md`.

### Triage labels

The five default labels: `needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: `GLOSSARY.md` and `docs/adr/` at the repo root. See `docs/agents/domain.md`.

## Worktrees

Remove a worktree as soon as it is no longer needed: its work is merged or pushed, its ticket is resolved, and no agent is still using it. Whoever orchestrated the work does this before ending the turn that finishes it, with `git worktree remove <path>` (no `--force`). A worktree holding uncommitted or unpushed work is still needed: keep it and report it.
