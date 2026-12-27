---
name: review-by-claude
description: Get an independent adversary review from Claude Code, run headless. Use when asked to have Claude review a plan, a diff or branch, or an executed plan, or to send disputes back to Claude for a re-review.
argument-hint: "'plan <path>', 'code', 'executed plan', or 're-review' with disputes"
---

# Review by Claude

Run `<this folder>/../delegate-to-claude/delegate.py`. If that script is missing, stop and report the error. Do not do the review yourself.

```bash
python3 <this folder>/../delegate-to-claude/delegate.py --read-only --model sonnet --effort medium [--project <folder>] skill request-plan-review <absolute plan path>
python3 <this folder>/../delegate-to-claude/delegate.py --read-only --model sonnet --effort medium [--project <folder>] skill request-execution-review code
python3 <this folder>/../delegate-to-claude/delegate.py --read-only --model sonnet --effort medium [--project <folder>] skill request-execution-review executed plan [path]
python3 <this folder>/../delegate-to-claude/delegate.py resume <run-dir> - <<'EOF'
Re-Review

<full disputes>
EOF
python3 <this folder>/../delegate-to-claude/delegate.py wait <run-dir>
```

For a plan outside Git, pass `--project <folder>`.
For a re-review, pass `-` as the message. Send `Re-Review` and the full disputes on stdin with a quoted heredoc (`<<'EOF'`).

1. Launch one of the first four forms. The script prints the run directory and returns at once.
2. Run `wait`. `wait` can block for up to 9 minutes. Raise your shell timeout before you run it. If `wait` exits with code 75, run `wait` again.
3. Return the output of `wait` verbatim. Do not review the work yourself. Do not summarize, edit, or renumber the findings.

If launch or `wait` fails, report the output. Do not relaunch the review. Do not change the model.
