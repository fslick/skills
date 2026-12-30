---
name: delegate-to-claude
description: Delegate a task that can edit files to Claude Code. Use for a plan to implement, a named skill to run, or a follow-up to a prior delegate-to-claude run.
argument-hint: "'plan <path>', 'skill <name> [args]', or 'resume <prior-run-dir> <message>'"
---

# Delegate to Claude

`delegate.py` in this folder handles isolation, baseline, launch, validation, and the change report. Run the script and return its output.

```bash
python3 <this folder>/delegate.py [options] plan <path>
python3 <this folder>/delegate.py [options] skill <name> [args]
python3 <this folder>/delegate.py resume <prior-run-dir> - <<'EOF'
<message>
EOF
python3 <this folder>/delegate.py wait <run-dir>
```

Put options before the form: `--project <dir>`, `--read-only`, `--web`, `--model`, `--effort`. Pass only the options that the user gives. Without `--model` or `--effort`, Claude uses its own default. Do not pick one yourself.

- `--read-only` stops the child from changing files. It allows `--project` to point to a folder outside Git. A `resume` keeps `--read-only`.
- `--web` turns on `WebSearch` and `WebFetch`. Both are off by default.

A run can read any file that the user's account can read, but its file tools change files only in the project.

For `resume`, pass `-` as the message. Send the message on stdin with a quoted heredoc (`<<'EOF'`). A positional message still works for short text without shell characters.

1. Launch the run. The script prints the run directory and returns at once.
2. Run `wait`. `wait` can block for up to 9 minutes. Raise your shell timeout before you run it. If `wait` exits with code 75, run `wait` again.
3. Return the output of `wait` verbatim. It contains Claude's final message, the changes, any refused commands, the run details, and the resume hint.

If launch or `wait` fails, report its output. `FAIL git` means Claude made a Git change. Tell the user. Undo nothing yourself. Do not relaunch the run. Do not change the model. Do not do the task yourself.
