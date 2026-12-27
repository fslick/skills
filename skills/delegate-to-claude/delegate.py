#!/usr/bin/env python3
"""Run one headless task in Claude Code, then validate it. Stdlib only.

  delegate.py [options] plan PATH            implement a plan
  delegate.py [options] skill NAME [ARGS]    run a named skill
  delegate.py resume RUN_DIR MESSAGE         follow up (`-` reads MESSAGE from stdin)
  delegate.py wait RUN_DIR                   block until done, validate, print the report

The first three print RUN_DIR and return at once. `wait` exits 0 = complete, 1 = incomplete, 75 = still running.
A git call that this task must not make also counts as incomplete.
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
FLAGS = [
    "-p", "--setting-sources", "--strict-mcp-config", "--disable-slash-commands",
    "--output-format", "--model", "--effort", "--resume",
    "--permission-mode", "--tools", "--allowedTools", "--disallowedTools",
    "--settings", "--append-system-prompt",
]
CONTRACT = (
    "Implement the plan as written and run its verification. Ask nothing: where the plan is ambiguous or you are "
    "blocked, stop and report. End with a report of what you did, verified, deviated from, and left open.")
GUARD = ("Edit files in place and leave them unstaged. Hard guardrail: never run git add, commit, branch, checkout, "
         "switch, stash, reset, rebase, push or worktree.")
READ_ONLY_GUARD = (
    "You cannot change files. Do not save a report and do not print a path. Return the complete report as your final "
    "message. Hard guardrail: never run git add, commit, branch, checkout, switch, stash, reset, rebase, push or worktree.")
SIGNED_OUT = re.compile(r"\b(not (logged|signed) in|log in|sign in|unauthori[sz]ed)\b", re.I)
SECRET = re.compile(r"(?i)\b(sk-[\w-]{8,}|eyJ[\w.-]{20,}|(?:bearer|token|key|secret)[\"'=: ]+[\w.-]{12,})")
WRITABLE_SANDBOX = {
    "enabled": True,
    "autoAllowBashIfSandboxed": True,
    "allowUnsandboxedCommands": False,
    "failIfUnavailable": True,
}
WRITABLE_DISALLOWED = (
    "Bash(git add:*),Bash(git commit:*),Bash(git push:*),Bash(git reset:*),"
    "Bash(git stash:*),Bash(git checkout:*),Bash(git switch:*),"
    "Bash(git branch:*),Bash(git rebase:*),Bash(git worktree:*)"
)
ALLOWED_TOOLS = (
    "Read,Grep,Glob,"
    "Bash(git diff:*),Bash(git log:*),Bash(git show:*),Bash(git merge-base:*),"
    "Bash(git rev-parse:*),Bash(git status:*),Bash(git ls-files:*),Bash(ls:*)"
)
SYSTEM_PROMPT = (
    "Run exactly one command in each Bash call, with no `;`, `&&`, `|` or `$(...)`. "
    "The only Git commands that you can run are `git diff`, `git log`, `git show`, "
    "`git merge-base`, `git rev-parse`, `git status` and `git ls-files`. "
    "To find the base branch, use `git rev-parse`. "
    "If a command is refused, run the allowed commands one at a time."
)


def run(cmd, cwd=None, check=True):
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if check and r.returncode:
        sys.exit(f"{' '.join(cmd[:4])} failed: {(r.stderr or r.stdout).strip()[:500]}")
    return r.stdout


def find_project(given, read_only=False):
    folder = Path(given or ".").resolve()
    if not folder.is_dir():
        sys.exit(f"project directory does not exist: {folder}")
    r = subprocess.run(["git", "-C", str(folder), "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    root = Path(r.stdout.strip()).resolve() if r.returncode == 0 and r.stdout.strip() else None
    if read_only:
        if not root:
            return str(folder), False
        run(["git", "-C", str(root), "rev-parse", "HEAD"])
        return str(root), True
    if not root or (given and root != folder):
        sys.exit(f"{folder} is not a git repository root; pass --project <root>")
    run(["git", "-C", str(root), "rev-parse", "HEAD"])
    return str(root), True


# ---------------------------------------------------------------- change detection

def snapshot(project):
    """Git status, content hashes (edits to already-dirty files), the whole index with its blob IDs, HEAD and local refs."""
    def lines(*args):
        return [x for x in run(["git", "-C", project, *args]).split("\0") if x]
    status, entries = {}, iter(lines("status", "--porcelain=v1", "-uall", "-z"))
    for entry in entries:
        status[entry[3:]] = entry[:2]
        if "R" in entry[:2] or "C" in entry[:2]:
            status.setdefault(next(entries), "D ")
    hashes = {}
    for name in lines("ls-files", "-z", "--modified", "--others", "--exclude-standard"):
        p = Path(project, name)
        if p.is_symlink():
            hashes[name] = "link " + os.readlink(p)
        else:
            hashes[name] = hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else "ABSENT"
    head = run(["git", "-C", project, "rev-parse", "HEAD"]) + run(["git", "-C", project, "symbolic-ref", "-q", "HEAD"], check=False)
    index = {name: meta for meta, name in (x.split("\t", 1) for x in lines("ls-files", "--stage", "-z"))}
    # Remote-tracking refs stay out: an editor's background fetch moves them.
    refs = dict(x.split() for x in run(["git", "-C", project, "for-each-ref", "--format=%(refname) %(objectname)",
                                        "refs/heads", "refs/tags", "refs/stash"]).splitlines())
    return {"status": status, "hashes": hashes, "head": head, "index": index, "refs": refs}


def compare(project, before, after):
    """(delta lines, violation lines, paths whose diffstat is attributable to this run)"""
    delta, violations, clean = [], [], []
    for path in sorted({*before["status"], *after["status"], *before["hashes"], *after["hashes"]}):
        sb, sa = before["status"].get(path), after["status"].get(path)
        hb, ha = before["hashes"].get(path), after["hashes"].get(path)
        if (sb, hb) != (sa, ha):
            if not os.path.lexists(Path(project, path)) and hb != "ABSENT":
                label = "removed"
            elif sb:
                label = "changed (already dirty)"  # git cannot separate these edits from earlier ones
            elif sa == "??":
                label = "new"
            else:
                label = "changed"
            delta.append(f"{label}: {path}")
            if not sb and label != "new":
                clean.append(path)
    if before["head"] != after["head"]:
        violations.append("HEAD moved")
    for key, label in (("refs", "ref"), ("index", "index")):
        a, b = before[key], after[key]
        violations += [f"{label} changed: {name}" for name in sorted({*a, *b}) if a.get(name) != b.get(name)]
    return delta, violations, clean


# ---------------------------------------------------------------- Claude command and checks

# shortcut: Claude Code permission rules still refuse filenames with *, ? or braces even when escaped.
def read_rule(path):
    escaped = re.sub(r"([\\\[\]*?{}])", r"\\\1", "/" + path.lstrip("/"))
    return f"Read(/{escaped})"


def command_for(m):
    cmd = [
        "claude", "-p",
        "--setting-sources", "",
        "--strict-mcp-config",
        "--disable-slash-commands",
        "--output-format", "json",
    ]
    read_rules = [read_rule(p) for p in m.get("outside_reads") or []]
    if m.get("read_only"):
        tools = "Read,Grep,Glob,Bash" + (",WebSearch,WebFetch" if m.get("web") else "")
        allowed = ALLOWED_TOOLS + (",WebSearch,WebFetch" if m.get("web") else "")
        cmd += [
            "--permission-mode", "dontAsk",
            "--tools", tools,
            "--allowedTools", allowed,
            "--disallowedTools", "Bash(git * --output*)",
            "--append-system-prompt", SYSTEM_PROMPT,
        ]
        if read_rules:
            cmd += ["--settings", json.dumps({"permissions": {"allow": read_rules}}, separators=(",", ":"))]
    else:
        tools = "Read,Grep,Glob,Bash,Edit,Write" + (",WebSearch,WebFetch" if m.get("web") else "")
        settings = {"sandbox": dict(WRITABLE_SANDBOX)}
        if read_rules:
            settings["permissions"] = {"allow": read_rules}
        cmd += [
            "--permission-mode", "acceptEdits",
            "--tools", tools,
            "--settings", json.dumps(settings, separators=(",", ":")),
            "--disallowedTools", WRITABLE_DISALLOWED,
        ]
        if m.get("web"):
            cmd += ["--allowedTools", "WebSearch,WebFetch"]
    if m.get("model"):
        cmd += ["--model", m["model"]]
    if m.get("effort"):
        cmd += ["--effort", m["effort"]]
    if m.get("session"):
        cmd += ["--resume", m["session"]]
    return cmd


def format_denial(item):
    if isinstance(item, str):
        return item
    if isinstance(item, dict):
        tool = item.get("tool_name") or item.get("tool") or ""
        inp = item.get("tool_input") or item.get("input") or {}
        if isinstance(inp, dict):
            detail = inp.get("command") or inp.get("file_path") or inp.get("path") or json.dumps(inp)
        else:
            detail = str(inp)
        if tool and detail:
            return f"{tool}: {detail}"
        return detail or tool or json.dumps(item)
    return str(item)


def checks_for(m, out):
    raw = (out / "stdout").read_text(errors="replace")
    try:
        data = json.loads(raw)
    except ValueError:
        data = None
    if not isinstance(data, dict):
        return "", [("result", False, "stdout is not valid JSON")], []
    result_text = data.get("result")
    if isinstance(result_text, str) and result_text:
        (out / "last-message.md").write_text(result_text)
    session = data.get("session_id") or ""
    nonempty = isinstance(result_text, str) and bool(result_text.strip())
    ok = data.get("subtype") == "success" and data.get("is_error") is False and nonempty
    why = f"subtype {data.get('subtype')}, is_error {data.get('is_error')}, result {'nonempty' if nonempty else 'empty'}"
    refused = [format_denial(x) for x in (data.get("permission_denials") or [])]
    return session, [("result", ok, why)], refused


# ---------------------------------------------------------------- run lifecycle

def resolve_skill(project, name):
    for base in (Path(project, ".claude/skills", name), Path(project, ".agents/skills", name)):
        skill_md = base / "SKILL.md"
        if skill_md.is_file():
            return skill_md.resolve(), False
    sibling = HERE.parent / name
    skill_md = sibling / "SKILL.md"
    if not skill_md.is_file():
        sys.exit(f"skill {name!r} is neither in the project nor beside this skill")
    if [p.name for p in sibling.iterdir() if p.name not in ("SKILL.md", ".DS_Store", "agents")]:
        sys.exit(f"{sibling} has more files than SKILL.md; it only works from inside the project")
    resolved = skill_md.resolve()
    outside = not resolved.is_relative_to(Path(project).resolve())
    return resolved, outside


def prompt_for(m, message):
    harness = "You are running in Claude Code" + (f" on model {m['model']}" if m["model"] else "") + " (Anthropic Claude family)."
    guard = READ_ONLY_GUARD if m.get("read_only") else GUARD
    if message is not None:
        return f"{harness}\n\n{message}\n\n{guard}\n"
    if m["form"] == "plan":
        return (f"{harness}\n\n{CONTRACT} {guard}\n\nPlan: {m['target']}\n\n"
                "Read and follow the project's agent instruction files.\n")
    head = "Run headless. Where the skill says to ask the user, stop and report what you would have asked."
    skill_file, is_outside = resolve_skill(m["project"], m["target"])
    if is_outside:
        m.setdefault("outside_reads", [])
        if str(skill_file) not in m["outside_reads"]:
            m["outside_reads"].append(str(skill_file))
    call = f"Read `{skill_file}` and follow it." + (f" Arguments: {m['args']}" if m["args"] else "")
    return (f"{call}\n\n{harness}\n\n{head} {guard}\n\n"
            "Read and follow the project's agent instruction files.\n")


def start(m, message=None, in_git=True):
    r = subprocess.run(["claude", "--help"], capture_output=True, text=True, stdin=subprocess.DEVNULL)
    help_text = r.stdout + r.stderr
    missing = [f for f in FLAGS if f not in help_text]
    if missing:
        sys.exit(f"claude no longer supports {missing}")
    prompt = prompt_for(m, message)
    out = Path(tempfile.mkdtemp(prefix="delegate-claude.", dir="/tmp"))
    (out / "prompt.txt").write_text(prompt)
    if in_git:
        (out / "before.json").write_text(json.dumps(snapshot(m["project"])))
    command = command_for(m)
    (out / "meta.json").write_text(json.dumps(m, indent=2))
    # The wrapper records the exit status even when this process is long gone.
    child = subprocess.Popen(
        ["sh", "-c", 'out=$1; shift; "$@" < "$out/prompt.txt" > "$out/stdout" 2> "$out/stderr.txt"; echo $? > "$out/exit.txt"',
         "sh", str(out), *command], cwd=m["project"], start_new_session=True,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    (out / "pid.txt").write_text(str(child.pid))
    print(out)


def alive(pid):
    try:
        state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
        return bool(state) and not state.startswith("Z")
    except OSError:
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True


def wait(out, seconds):
    pid, deadline = int((out / "pid.txt").read_text()), time.time() + seconds
    while not (out / "exit.txt").exists():
        if not alive(pid):
            time.sleep(0.5)
            if not (out / "exit.txt").exists():
                (out / "exit.txt").write_text("killed")
            break
        if time.time() > deadline:
            print(f"still running; call again: delegate.py wait {out}")
            return 75
        time.sleep(1)
    if not (out / "report.md").exists():  # the report is a record: never recompute it against a later tree
        validate(out)
    print((out / "report.md").read_text())
    return int(bool(re.search(r"^FAIL ", (out / "validate.txt").read_text(), re.M)))


def validate(out):
    m = json.loads((out / "meta.json").read_text())
    project, stderr = m["project"], (out / "stderr.txt").read_text(errors="replace")
    code = (out / "exit.txt").read_text().strip()
    session, checks, refused = checks_for(m, out)
    checks.insert(0, ("exit", code == "0", f"exit status {code}"))
    if not m.get("read_only"):
        checks.append(("refused", not refused, "; ".join(refused) if refused else "none"))
    if m["session"]:
        checks.append(("session", session == m["session"], f"expected {m['session']}, got {session}"))
    signed_out = SIGNED_OUT.search(stderr)
    checks.append(("signin", not signed_out, "claude is not signed in" if signed_out else "ok"))
    m["session"] = session or m["session"]
    (out / "meta.json").write_text(json.dumps(m, indent=2))

    before_file = out / "before.json"
    if before_file.exists():
        delta, violations, clean = compare(project, json.loads(before_file.read_text()), snapshot(project))
        checks.append(("git", not violations, "; ".join(violations[:20]) or "index, HEAD and local refs are unchanged"))
        stat = run(["git", "-C", project, "diff", "--stat", "--", *clean], check=False) if clean else ""
    else:
        delta, violations, stat = [], [], ""
        checks.append(("git", True, "not a repository, not checked"))
    (out / "delta.txt").write_text("\n".join(delta) + "\n" if delta else "")
    (out / "violations.txt").write_text("\n".join(violations) + "\n" if violations else "")
    (out / "diffstat.txt").write_text(stat)
    (out / "validate.txt").write_text("".join(f"{'PASS' if ok else 'FAIL'} {n}: {why}\n" for n, ok, why in checks))

    ok = all(c[1] for c in checks)
    parts = []
    if ok:
        parts.append((out / "last-message.md").read_text())
    else:
        parts.append("INCOMPLETE. Do not relaunch without the user.\n" + (out / "validate.txt").read_text())
        parts.append("stderr (last 30 lines):\n" + SECRET.sub("[masked]", "\n".join(stderr.splitlines()[-30:])))
        message = out / "last-message.md"
        if message.exists():
            parts.append("The child's report, unconfirmed:\n" + message.read_text())
    parts.append("---\n" + "Changes:\n" + ("\n".join(delta) or "none") + ("\n" + stat if stat else ""))
    if refused:
        parts.append("Refused:\n" + "\n".join(refused))
    shown = {k: "claude default" if m[k] is None else m[k]
             for k in ("project", "model", "effort", "read_only", "web", "session") if k in m}
    parts.append(f"Run: {out}\n{json.dumps(shown)}")
    if m["session"]:
        parts.append(f"Resume: delegate-to-claude resume {out} -  (send the message on stdin with a quoted heredoc)")
    (out / "report.md").write_text("\n\n".join(parts) + "\n")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--project", help="project folder (must be a git root unless --read-only); default: the current one")
    p.add_argument("--read-only", action="store_true", help="prevent the child from writing to the project; allow a project outside Git")
    p.add_argument("--web", action="store_true", help="turn on web search and web fetch")
    p.add_argument("--model", help="default: whatever claude is configured to use")
    p.add_argument("--effort", help="default: whatever claude is configured to use")
    p.add_argument("--seconds", type=int, default=540, help="how long one `wait` blocks")
    p.add_argument("form", choices=("plan", "skill", "resume", "wait"))
    p.add_argument("target")
    p.add_argument("args", nargs=argparse.REMAINDER)
    a = p.parse_args()
    if a.form == "wait":
        return wait(Path(a.target).resolve(), a.seconds)
    if not shutil.which("claude"):
        sys.exit("claude is not on PATH")
    text = " ".join(a.args)
    if a.form == "resume":
        prior = Path(a.target).resolve()
        m = json.loads((prior / "meta.json").read_text())
        if not m.get("session"):
            sys.exit(f"{prior} has no recorded session; it cannot be resumed")
        m["read_only"] = bool(m.get("read_only")) or a.read_only
        m.setdefault("web", False)
        m.setdefault("outside_reads", [])
        project, in_git = find_project(m["project"], read_only=m["read_only"])
        m["project"], m["prior_run"] = project, str(prior)
        message = sys.stdin.read() if text == "-" else text
        if not message.strip():
            sys.exit("resume needs a message")
        return start(m, message, in_git=in_git)
    if a.form == "plan":
        plan = Path(a.target).resolve()
        if not plan.is_file() or not plan.stat().st_size:
            sys.exit(f"plan is missing or empty: {plan}")
        a.target = str(plan)
    project, in_git = find_project(a.project, read_only=a.read_only)
    outside_reads = []
    if a.form == "plan" and not Path(a.target).is_relative_to(Path(project).resolve()):
        outside_reads = [a.target]
    m = {"form": a.form, "target": a.target, "args": text, "project": project, "model": a.model,
         "effort": a.effort, "read_only": a.read_only, "web": a.web, "session": "",
         "outside_reads": outside_reads, "prior_run": ""}
    return start(m, in_git=in_git)


if __name__ == "__main__":
    sys.exit(main())
