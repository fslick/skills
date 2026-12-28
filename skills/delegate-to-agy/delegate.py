#!/usr/bin/env python3
"""Run one headless task in Antigravity CLI (agy), then validate it. Stdlib only.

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
FLAGS = ["-p", "--model", "--effort", "--sandbox", "--settings", "--log-file", "--output-format", "--conversation", "--add-dir"]
CONTRACT = (
    "Implement the plan as written and run its verification. Ask nothing: where the plan is ambiguous or you are "
    "blocked, stop and report. End with a report of what you did, verified, deviated from, and left open.")
GUARD = ("Edit files in place and leave them unstaged. Hard guardrail: never run git add, commit, branch, checkout, "
         "switch, stash, reset, rebase, push or worktree.")
SIGNED_OUT = re.compile(r"\b(not (logged|signed) in|log in|sign in|unauthori[sz]ed)\b", re.I)
SECRET = re.compile(r"(?i)\b(sk-[\w-]{8,}|eyJ[\w.-]{20,}|(?:bearer|token|key|secret)[\"'=: ]+[\w.-]{12,})")


def run(cmd, cwd=None, check=True):
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if check and r.returncode:
        sys.exit(f"{' '.join(cmd[:4])} failed: {(r.stderr or r.stdout).strip()[:500]}")
    return r.stdout


def find_project(given):
    folder = Path(given or ".").resolve()
    r = subprocess.run(["git", "-C", str(folder), "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    root = Path(r.stdout.strip()).resolve() if r.returncode == 0 else None
    if not root or (given and root != folder):
        sys.exit(f"{folder} is not a git repository root; pass --project <root>")
    run(["git", "-C", str(root), "rev-parse", "HEAD"])
    return str(root)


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


# ---------------------------------------------------------------- agy command and checks

def command_for(m, out):
    if "No MCP servers configured" not in run(["agy", "mcp", "list"], cwd="/tmp"):
        sys.exit("agy has user-level MCP servers; the user must disable them first (`agy mcp list`)")
    # The policy proxy denies network, MCP and outside reads unless this session's allow list names them.
    allow = [f"read_file({p})" for p in m["outside_reads"]] + (["read_url(*)"] if m["network"] or m["web"] else [])
    servers = Path(m["project"], ".agents/mcp_config.json")
    if m["project_mcp"] and servers.exists():
        allow += [f"mcp({n}/*)" for n in json.loads(servers.read_text()).get("mcpServers", {})]
    m["allow"] = allow
    settings = []
    if allow:
        (out / "settings.json").write_text(json.dumps({"permissions": {"allow": allow}}))
        settings = ["--settings", str(out / "settings.json")]
    return ["agy", "-p", (out / "prompt.txt").read_text(), "--sandbox", "--add-dir", m["scratch"],
            *(["--model", m["model"]] if m["model"] else []), *(["--effort", m["effort"]] if m["effort"] else []),
            *(["--conversation", m["session"]] if m["session"] else []), *settings,
            "--log-file", str(out / "agy.log"), "--output-format", "json"]


def last_denied(session):
    if not session:
        return ""
    transcript = Path.home() / ".gemini/antigravity-cli/brain" / session / ".system_generated/logs/transcript_full.jsonl"
    last = ""
    try:
        with transcript.open(errors="replace") as log:
            for line in log:
                try:
                    step = json.loads(line)
                except ValueError:
                    continue
                if isinstance(step, dict) and isinstance(step.get("error"), str):
                    target = step["error"].partition("user denied permission for ")[2]
                    if target:
                        last = target.splitlines()[0]
    except OSError:
        return ""
    return SECRET.sub("[masked]", last)


def checks_for(m, out):
    try:
        r = json.loads((out / "stdout").read_text())
    except ValueError:
        r = {}
    if r.get("response"):
        (out / "last-message.md").write_text(r["response"])
    denied = r.get("denied_actions") or []
    detail = f"status {r.get('status')}, denied {json.dumps(denied)}"
    if denied:
        target = last_denied(r.get("conversation_id") or m["session"])
        if target:
            detail += f", last denied: {target}"
    # The JSON never names the model, and agy can fall back silently: the log is the only evidence.
    models = dict(x.split("\t", 1) for x in run(["agy", "models"], check=False).splitlines() if "\t" in x)
    want, log = models.get(m["model"]), (out / "agy.log").read_text(errors="replace") if (out / "agy.log").exists() else ""
    head, resolved, tail = log.partition(f"Resolving model {m['model']}\n")
    early, labels = (re.findall(r'Propagating selected model override to backend: label="(.*)"', x) for x in (head, tail))
    checks = [
        # A denied command also returns SUCCESS, with an empty response.
        ("result", r.get("status") == "SUCCESS" and bool(r.get("response")) and not denied, detail),
    ]
    if m["model"]:  # without --model there is nothing to fall back from
        checks.append(("model", bool(want and resolved) and not early and set(labels) == {want},
                       f"expected {want!r}, log shows {sorted(set(labels))}, before resolving {sorted(set(early))}"))
    return r.get("conversation_id", ""), checks, str(r.get("error") or "")


# ---------------------------------------------------------------- run lifecycle

def prompt_for(m, message):
    harness = "You are running in Antigravity CLI (agy)."
    if m["model"]:
        family = "Claude" if "claude" in m["model"] else "GPT-OSS" if "gpt" in m["model"] else "Gemini"
        harness = f"You are running in Antigravity CLI (agy) on model {m['model']} ({family})."
    harness += (f"\n\nPut every file that you make outside the project in {m['scratch']}, even where a skill names "
                "another /tmp path. An edit to any other file outside the project is denied and ends the run.")
    if message is not None:
        return f"{harness}\n\n{message}\n\n{GUARD}\n"
    if m["form"] == "plan":
        return (f"{harness}\n\n{CONTRACT} {GUARD}\n\nPlan: {m['target']}\n\n"
                "Read and follow the project's agent instruction files.\n")
    head = "Run headless. Where the skill says to ask the user, stop and report what you would have asked."
    if Path(m["project"], ".agents/skills", m["target"], "SKILL.md").exists():
        call = f"/{m['target']} {m['args']}".rstrip()
    else:
        sibling = HERE.parent / m["target"]
        if not (sibling / "SKILL.md").exists():
            sys.exit(f"skill {m['target']!r} is neither in the project nor beside this skill")
        if [p.name for p in sibling.iterdir() if p.name not in ("SKILL.md", ".DS_Store", "agents")]:
            sys.exit(f"{sibling} has more files than SKILL.md; it only works from inside the project")
        m["outside_reads"].append(str(sibling / "SKILL.md"))
        call = f"Read `{sibling / 'SKILL.md'}` and follow it. Arguments: {m['args']}"
    return f"{call}\n\n{harness}\n\n{head} {GUARD}\n"


def start(m, message=None):
    r = subprocess.run(["agy", "--help"], capture_output=True, text=True, stdin=subprocess.DEVNULL)
    help_text = r.stdout + r.stderr  # agy prints help on stderr
    missing = [f for f in FLAGS if f not in help_text]
    if missing:
        sys.exit(f"agy no longer supports {missing}")
    out = Path(tempfile.mkdtemp(prefix="delegate-agy.", dir="/tmp"))
    scratch = m.get("scratch")
    if not (isinstance(scratch, str) and scratch and Path(scratch).is_dir()):
        m["scratch"] = str(Path(tempfile.mkdtemp(prefix="delegate-agy-scratch.", dir="/tmp")).resolve())
    (out / "prompt.txt").write_text(prompt_for(m, message))
    (out / "before.json").write_text(json.dumps(snapshot(m["project"])))
    command = command_for(m, out)
    (out / "meta.json").write_text(json.dumps(m, indent=2))
    # The wrapper records the exit status even when this process is long gone.
    child = subprocess.Popen(
        ["sh", "-c", 'out=$1; shift; "$@" > "$out/stdout" 2> "$out/stderr.txt"; echo $? > "$out/exit.txt"',
         "sh", str(out), *command], cwd=m["project"], start_new_session=True,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    (out / "pid.txt").write_text(str(child.pid))
    print(out)


def alive(pid):
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(state) and not state.startswith("Z")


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
    session, checks, error = checks_for(m, out)
    checks.insert(0, ("exit", code == "0", f"exit status {code}"))
    if m["session"]:
        checks.append(("session", session == m["session"], f"expected {m['session']}, got {session}"))
    else:
        checks.append(("session", bool(session), session or "no conversation_id; this run cannot be resumed"))
    signed_out = SIGNED_OUT.search(stderr + error)
    checks.append(("signin", not signed_out, "agy is not signed in" if signed_out else "ok"))
    m["session"] = session or m["session"]
    (out / "meta.json").write_text(json.dumps(m, indent=2))

    delta, violations, clean = compare(project, json.loads((out / "before.json").read_text()), snapshot(project))
    checks.append(("git", not violations, "; ".join(violations[:20]) or "index, HEAD and local refs are unchanged"))
    stat = run(["git", "-C", project, "diff", "--stat", "--", *clean], check=False) if clean else ""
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
        parts.append("stderr (last 30 lines):\n" + SECRET.sub("[masked]", "\n".join((stderr + "\n" + error).splitlines()[-30:])))
        message = out / "last-message.md"
        if message.exists():
            parts.append("The child's report, unconfirmed:\n" + message.read_text())
    parts.append("---\n" + "Changes:\n" + ("\n".join(delta) or "none") + ("\n" + stat if stat else ""))
    shown = {k: "agy default" if m[k] is None else m[k] for k in ("project", "scratch", "model", "effort", "network", "web", "project_mcp", "allow", "session") if k in m}
    parts.append(f"Run: {out}\n{json.dumps(shown)}")
    if m["session"]:
        parts.append(f'Resume: delegate-to-agy resume {out} "<message>"')
    (out / "report.md").write_text("\n\n".join(parts) + "\n")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--project", help="git root; default: the current one")
    p.add_argument("--project-mcp", action="store_true", help="allow the servers in .agents/mcp_config.json, outside the sandbox")
    p.add_argument("--network", action="store_true", help="allow reading any URL")
    p.add_argument("--web", action="store_true", help="same as --network; web search is always on")
    p.add_argument("--model", help="default: whatever agy is configured to use")
    p.add_argument("--effort", help="default: whatever agy is configured to use")
    p.add_argument("--seconds", type=int, default=540, help="how long one `wait` blocks")
    p.add_argument("form", choices=("plan", "skill", "resume", "wait"))
    p.add_argument("target")
    p.add_argument("args", nargs=argparse.REMAINDER)
    a = p.parse_args()
    if a.form == "wait":
        return wait(Path(a.target).resolve(), a.seconds)
    if not shutil.which("agy"):
        sys.exit("agy is not on PATH")
    text = " ".join(a.args)
    if a.form == "resume":
        prior = Path(a.target)
        m = json.loads((prior / "meta.json").read_text())
        if not m.get("session"):
            sys.exit(f"{prior} has no recorded session; it cannot be resumed")
        m["project"], m["prior_run"] = find_project(m["project"]), str(prior)
        message = sys.stdin.read() if text == "-" else text
        if not message.strip():
            sys.exit("resume needs a message")
        return start(m, message)
    if a.form == "plan":
        plan = Path(a.target).resolve()
        if not plan.is_file() or not plan.stat().st_size:
            sys.exit(f"plan is missing or empty: {plan}")
        a.target = str(plan)
    m = {"form": a.form, "target": a.target, "args": text, "project": find_project(a.project), "model": a.model,
         "effort": a.effort, "network": a.network, "web": a.web, "project_mcp": a.project_mcp, "session": "",
         "outside_reads": [a.target] if a.form == "plan" else [], "prior_run": ""}
    return start(m)


if __name__ == "__main__":
    sys.exit(main())
