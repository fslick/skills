---
name: delegate-to-agy
description: Delegate a task that can edit files to Antigravity CLI (agy). Use for a plan to implement, a named skill to run, or a follow-up to a prior delegate-to-agy run.
argument-hint: "'plan <path>', 'skill <name> [args]', or 'resume <prior-run-dir> <message>'"
---

# Delegate to agy

`delegate.py` in this folder does the work: isolation, baseline, launch, validation, change report. You launch, wait and relay.

```bash
python3 <this folder>/delegate.py [options] plan <path>
python3 <this folder>/delegate.py [options] skill <name> [args]
python3 <this folder>/delegate.py resume <prior-run-dir> <message>   # or `-` with the message on stdin
python3 <this folder>/delegate.py wait <run-dir>
```

Options go before the form: `--project <git root>`, `--project-mcp`, `--network`, `--web`, `--model`, `--effort`. Pass on only what the user gave. Without `--model` or `--effort`, agy uses its own configured default, so do not pick one yourself.

- `--network` and `--web` do the same: they let agy read any URL. Its web search is always on.
- `--project-mcp` allows the servers in the project's `.agents/mcp_config.json`. They run outside the sandbox, so use it only for a trusted repo.

1. Launch. It prints the run directory and returns.
2. Run `wait` (it blocks up to 9 minutes, so raise your shell timeout). Repeat while it exits 75.
3. Return the output of `wait` verbatim. It is agy's final message, then the changes, run details and resume hint.

If launch or `wait` fails, report its output. `FAIL git` means that agy made a git change: tell the user, and undo nothing yourself. `FAIL result` lists the actions that agy was denied and, when known, the last denied target, `FAIL model` means that agy may have used another model, and `FAIL session` means that the run cannot be resumed reliably. If launch stops because agy has user-level MCP servers, the user must disable them. Do not relaunch, change the model, or do the task yourself: the caller decides.
