---
name: delegate-to-codex
description: Delegate a task that can edit files to Codex CLI. Use for a plan to implement, a named skill to run, or a follow-up to a prior delegate-to-codex run.
argument-hint: "'plan <path>', 'skill <name> [args]', or 'resume <prior-run-dir> <message>'"
---

# Delegate to Codex

`delegate.py` in this folder does the work: isolation, baseline, launch, validation, change report. You launch, wait and relay.

```bash
python3 <this folder>/delegate.py [options] plan <path>
python3 <this folder>/delegate.py [options] skill <name> [args]
python3 <this folder>/delegate.py resume <prior-run-dir> - <<'EOF'
<message>
EOF
python3 <this folder>/delegate.py wait <run-dir>
```

Options go before the form: `--project <dir>`, `--read-only`, `--project-mcp`, `--network`, `--web`, `--model`, `--effort`. Pass on only what the user gave. Without `--model` or `--effort`, Codex uses its own configured default, so do not pick one yourself.

- `--read-only` stops the child from changing files. It allows `--project` to point to a folder outside Git. It refuses `--network` and `--project-mcp`. A `resume` keeps `--read-only`.
- `--network` gives shell commands network access. `--web` turns on web search. Both are off by default.
- `--project-mcp` trusts the project for this run and loads its MCP servers. They run outside the sandbox, so use it only for a trusted repo.

For `resume`, pass `-` and send the message on stdin with a quoted heredoc (`<<'EOF'`). A positional message still works for short text without shell characters.

1. Launch. It prints the run directory and returns.
2. Run `wait` (it blocks up to 9 minutes, so raise your shell timeout). Repeat while it exits 75.
3. Return the output of `wait` verbatim. It is Codex's final message, then the changes, run details and resume hint.

If launch or `wait` fails, report its output. `FAIL git` means that Codex made a git change: tell the user, and undo nothing yourself. Do not relaunch, change the model, or do the task yourself: the caller decides.
