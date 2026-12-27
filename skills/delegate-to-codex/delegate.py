#!/usr/bin/env python3
"""Run one headless task in Codex CLI, then validate it. Stdlib only.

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
FLAGS = ["--ignore-rules", "--json", "-o", "-m", "-C", "-s", "-c", "--disable", "--skip-git-repo-check"]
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
# Isolation from the user's own Codex setup. Flags win over config files.
ISO = ["--disable", "hooks", "--disable", "plugins", "--disable", "apps", "-c", "notify=[]"]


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


# ---------------------------------------------------------------- Codex command and checks

def isolation(project, project_mcp):
    """Disable every user-global MCP server for this run and prove it."""
    servers = json.loads(run(["codex", "mcp", "list", "--json", *ISO], cwd="/tmp"))
    extra = []
    if project_mcp:
        import tomllib  # Python 3.11+
        config = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"), "config.toml")
        trust = tomllib.loads(config.read_text()).get("projects", {}) if config.exists() else {}
        if trust.get(project, {}).get("trust_level") == "untrusted":
            sys.exit(f"{project} is marked untrusted in {config}; --project-mcp refused")
        extra += ["-c", "projects={%s={trust_level=\"trusted\"}}" % json.dumps(project)]
    if servers:
        # One map with quoted names: a dotted -c key would create a new server. Layers merge, so keep the transport.
        entries = []
        for s in servers:
            t = s["transport"]
            key = "command" if t["type"] == "stdio" else "url"
            entries.append(f"{json.dumps(s['name'])}={{{key}={json.dumps(t[key])},enabled=false}}")
        extra += ["-c", "mcp_servers={" + ",".join(entries) + "}"]
    names = {s["name"] for s in servers}
    left = [s["name"] for s in json.loads(run(["codex", "mcp", "list", "--json", *ISO, *extra], cwd=project))
            if s["enabled"] and s["name"] in names]
    if left:
        sys.exit(f"user-global MCP servers still enabled: {left}")
    return extra


def command_for(m, out):
    read_only = bool(m.get("read_only"))
    net = ["-c", "sandbox_workspace_write.network_access=true"] if m["network"] else []
    chosen = ["-m", m["model"]] if m["model"] else []
    if m["effort"]:
        chosen += ["-c", f'model_reasoning_effort="{m["effort"]}"']
    common = [*ISO, *isolation(m["project"], m["project_mcp"]), "-c", 'approval_policy="never"',
              *chosen, *net,
              "-c", f'web_search="{"live" if m["web"] else "disabled"}"', "--json",
              "-o", str(out / "last-message.md")]
    if read_only:
        common += ["--skip-git-repo-check"]
    sandbox = "read-only" if read_only else "workspace-write"
    if m["session"]:  # resume accepts neither -C nor -s
        return ["codex", "exec", "resume", "--ignore-rules", *common, "-c", f'sandbox_mode="{sandbox}"', m["session"], "-"]
    return ["codex", "exec", "--ignore-rules", *common, "-s", sandbox, "-C", m["project"], "-"]


def checks_for(m, out):
    events, bad = [], 0
    for line in (out / "stdout").read_text(errors="replace").splitlines():
        try:
            events.append(json.loads(line))
        except ValueError:
            bad += 1
    kinds = {e.get("type") for e in events}
    session = next((e.get("thread_id") for e in events if e.get("type") == "thread.started"), "")
    message = out / "last-message.md"
    return session, [
        ("events", not bad and bool(session) and "turn.completed" in kinds and not kinds & {"turn.failed", "error"},
         f"types {sorted(k for k in kinds if k)}, {bad} unparsable lines"),
        ("message", message.exists() and message.stat().st_size > 0, "last-message.md is nonempty"),
    ]


# ---------------------------------------------------------------- run lifecycle

def prompt_for(m, message):
    harness = "You are running in Codex CLI" + (f" on model {m['model']}" if m["model"] else "") + " (OpenAI GPT family)."
    guard = READ_ONLY_GUARD if m.get("read_only") else GUARD
    if message is not None:
        return f"{harness}\n\n{message}\n\n{guard}\n"
    if m["form"] == "plan":
        return (f"{harness}\n\n{CONTRACT} {guard}\n\nPlan: {m['target']}\n\n"
                "Read and follow the project's agent instruction files.\n")
    head = "Run headless. Where the skill says to ask the user, stop and report what you would have asked."
    if Path(m["project"], ".agents/skills", m["target"], "SKILL.md").exists():
        call = f"${m['target']} {m['args']}".rstrip()
    else:
        sibling = HERE.parent / m["target"]
        if not (sibling / "SKILL.md").exists():
            sys.exit(f"skill {m['target']!r} is neither in the project nor beside this skill")
        if [p.name for p in sibling.iterdir() if p.name not in ("SKILL.md", ".DS_Store", "agents")]:
            sys.exit(f"{sibling} has more files than SKILL.md; it only works from inside the project")
        call = f"Read `{sibling / 'SKILL.md'}` and follow it. Arguments: {m['args']}"
    return f"{call}\n\n{harness}\n\n{head} {guard}\n"


def start(m, message=None, in_git=True):
    help_text = run(["codex", "exec", "--help"], check=False)
    missing = [f for f in FLAGS if f not in help_text]
    if missing:
        sys.exit(f"codex no longer supports {missing}")
    out = Path(tempfile.mkdtemp(prefix="delegate-codex.", dir="/tmp"))
    (out / "prompt.txt").write_text(prompt_for(m, message))
    if in_git:
        (out / "before.json").write_text(json.dumps(snapshot(m["project"])))
    command = command_for(m, out)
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
    session, checks = checks_for(m, out)
    checks.insert(0, ("exit", code == "0", f"exit status {code}"))
    if m["session"]:
        checks.append(("session", session == m["session"], f"expected {m['session']}, got {session}"))
    signed_out = SIGNED_OUT.search(stderr)
    checks.append(("signin", not signed_out, "codex is not signed in" if signed_out else "ok"))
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
    shown = {k: "codex default" if m[k] is None else m[k]
             for k in ("project", "model", "effort", "read_only", "network", "web", "project_mcp", "session") if k in m}
    parts.append(f"Run: {out}\n{json.dumps(shown)}")
    if m["session"]:
        parts.append(f"Resume: delegate-to-codex resume {out} -  (send the message on stdin with a quoted heredoc)")
    (out / "report.md").write_text("\n\n".join(parts) + "\n")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--project", help="project folder (must be a git root unless --read-only); default: the current one")
    p.add_argument("--read-only", action="store_true", help="prevent the child from writing to the project; allow a project outside Git")
    p.add_argument("--project-mcp", action="store_true", help="trust the project for this run and load its MCP servers, outside the sandbox")
    p.add_argument("--network", action="store_true", help="give shell commands network access")
    p.add_argument("--web", action="store_true", help="turn on web search")
    p.add_argument("--model", help="default: whatever codex is configured to use")
    p.add_argument("--effort", help="default: whatever codex is configured to use")
    p.add_argument("--seconds", type=int, default=540, help="how long one `wait` blocks")
    p.add_argument("form", choices=("plan", "skill", "resume", "wait"))
    p.add_argument("target")
    p.add_argument("args", nargs=argparse.REMAINDER)
    a = p.parse_args()
    if a.form == "wait":
        return wait(Path(a.target).resolve(), a.seconds)
    if not shutil.which("codex"):
        sys.exit("codex is not on PATH")
    text = " ".join(a.args)
    if a.form == "resume":
        prior = Path(a.target).resolve()
        m = json.loads((prior / "meta.json").read_text())
        if not m.get("session"):
            sys.exit(f"{prior} has no recorded session; it cannot be resumed")
        m["read_only"] = bool(m.get("read_only")) or a.read_only
        if m["read_only"] and (m.get("network") or m.get("project_mcp") or a.network or a.project_mcp):
            sys.exit("--read-only cannot be combined with --network or --project-mcp")
        project, in_git = find_project(m["project"], read_only=m["read_only"])
        m["project"], m["prior_run"] = project, str(prior)
        message = sys.stdin.read() if text == "-" else text
        if not message.strip():
            sys.exit("resume needs a message")
        return start(m, message, in_git=in_git)
    if a.read_only and (a.network or a.project_mcp):
        sys.exit("--read-only cannot be combined with --network or --project-mcp")
    if a.form == "plan":
        plan = Path(a.target).resolve()
        if not plan.is_file() or not plan.stat().st_size:
            sys.exit(f"plan is missing or empty: {plan}")
        a.target = str(plan)
    project, in_git = find_project(a.project, read_only=a.read_only)
    m = {"form": a.form, "target": a.target, "args": text, "project": project, "model": a.model,
         "effort": a.effort, "read_only": a.read_only, "network": a.network, "web": a.web,
         "project_mcp": a.project_mcp, "session": "", "prior_run": ""}
    return start(m, in_git=in_git)


if __name__ == "__main__":
    sys.exit(main())
