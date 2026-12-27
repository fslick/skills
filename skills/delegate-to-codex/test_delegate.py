#!/usr/bin/env python3
"""python3 test_delegate.py  (tests the delegate.py beside it with a fake codex on PATH; no network, no quota)"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent

FAKE = r'''#!/usr/bin/env python3
import json, os, pathlib, sys
a = sys.argv[1:]
if "--help" in a:
    print("--ignore-rules --json -o -m -C -s -c --disable --skip-git-repo-check"); sys.exit()
if a[:2] == ["mcp", "list"]:
    print(json.dumps([{"name": "a.b", "enabled": not any("enabled=false" in x for x in a), "transport": {"type": "stdio", "command": "x"}}]))
    sys.exit()
prompt = sys.stdin.read()
mode = os.environ.get("FAKE_MODE", "")
if os.environ.get("FAKE_LOG"):
    pathlib.Path(os.environ["FAKE_LOG"]).write_text(json.dumps({"argv": a, "prompt": prompt}))
if mode != "nowrite":
    pathlib.Path("chosen.txt").write_text(f"{"-m" in a} {"model_reasoning_effort" in " ".join(a)}")
    pathlib.Path("made.txt").write_text(prompt); pathlib.Path("dirty.txt").write_text("child")
if mode == "commit": os.system("git add -A && git -c user.name=t -c user.email=noreply@example.com commit -qm x")
if mode.startswith("git "): os.system(mode)
if mode == "signedout": print("Error: not logged in", file=sys.stderr); sys.exit(1)
print(json.dumps({"type": "thread.started", "thread_id": "t1"}))
pathlib.Path(a[a.index("-o") + 1]).write_text("done \u201cverbatim\u201d")
print(json.dumps({"type": "turn.failed" if mode == "fail" else "turn.completed"}))
'''


def sh(*cmd, cwd=None, input=None, **env):
    return subprocess.run(cmd, cwd=cwd, input=input, capture_output=True, text=True, env={**os.environ, **env})


with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)
    (tmp / "bin").mkdir()
    (tmp / "bin/codex").write_text(FAKE)
    (tmp / "bin/codex").chmod(0o755)
    env = {"PATH": f"{tmp / 'bin'}:{os.environ['PATH']}", "CODEX_HOME": str(tmp)}

    def go(*args, mode="", n=[0]):
        n[0] += 1
        repo = tmp / f"repo{n[0]}"
        repo.mkdir()
        for c in (["init", "-q"], ["-c", "user.name=t", "-c", "user.email=noreply@example.com", "commit", "-q", "--allow-empty", "-m", "i"]):
            sh("git", *c, cwd=repo)
        (repo / "dirty.txt").write_text("mine")
        (repo / "staged.txt").write_text("mine")
        sh("git", "add", "staged.txt", cwd=repo)
        (repo / "plan.md").write_text("do it")
        r = sh(sys.executable, HERE / "delegate.py", *args, cwd=repo, FAKE_MODE=mode, **env)
        assert r.returncode == 0, r.stderr
        run = r.stdout.strip()
        w = sh(sys.executable, HERE / "delegate.py", "wait", run, **env)
        return repo, run, w

    repo, run, w = go("plan", "plan.md")
    assert w.returncode == 0, w.stdout + w.stderr
    assert w.stdout.startswith("done \u201cverbatim\u201d\n")
    assert "new: made.txt" in w.stdout and "changed (already dirty): dirty.txt" in w.stdout and "INCOMPLETE" not in w.stdout
    prompt = (repo / "made.txt").read_text()
    assert str(repo.resolve() / "plan.md") in prompt and "never run git add" in prompt
    # No pinned defaults: the CLI gets a model or effort only when the caller names one.
    assert (repo / "chosen.txt").read_text() == "False False" and " default" in w.stdout
    chosen, _, w = go("--model", "some-model", "--effort", "low", "plan", "plan.md")
    assert w.returncode == 0 and (chosen / "chosen.txt").read_text() == "True True", w.stdout
    # Quotes, $ and backticks reach the child unchanged; the report is a record.
    nasty = 'a "b" $HOME `id` \'c\''
    r = sh(sys.executable, HERE / "delegate.py", "resume", run, nasty, cwd=tmp, **env)
    assert sh(sys.executable, HERE / "delegate.py", "wait", r.stdout.strip(), **env).returncode == 0
    assert nasty in (repo / "made.txt").read_text()

    _, _, w = go("plan", "plan.md", mode="commit")
    assert w.returncode == 1 and "HEAD moved" in w.stdout and "verbatim" in w.stdout
    # The baseline has an untracked dirty.txt and a staged staged.txt.
    for command, want in (("git add dirty.txt", "index changed: dirty.txt"), ("git rm -q --cached staged.txt", "index changed: staged.txt"),
                          ("git rm -qf --cached staged.txt && echo new > staged.txt && git add staged.txt", "index changed: staged.txt"),
                          ("git branch side", "ref changed: refs/heads/side"),
                          ("git -c user.name=t -c user.email=noreply@example.com stash -q", "ref changed: refs/stash")):
        _, _, w = go("plan", "plan.md", mode=command)
        assert w.returncode == 1 and "FAIL git" in w.stdout and want in w.stdout, (command, w.stdout)
    for mode, want in (("fail", "FAIL"), ("signedout", "not signed in")):
        _, _, w = go("plan", "plan.md", mode=mode)
        assert w.returncode == 1 and want in w.stdout and w.stdout.startswith("INCOMPLETE"), (mode, w.stdout)
    (tmp / "plan.md").write_text("x")
    r = sh(sys.executable, HERE / "delegate.py", "plan", "plan.md", cwd=tmp, **env)
    assert r.returncode and "not a git repository root" in r.stderr
    r = sh(sys.executable, HERE / "delegate.py", "skill", "request-plan-review", "plan.md", cwd=tmp, **env)
    assert r.returncode and "not a git repository root" in r.stderr

    # Resume hint uses `-` with a quoted heredoc note.
    assert f"Resume: delegate-to-codex resume {Path(run).resolve()} -  (send the message on stdin with a quoted heredoc)" in (Path(run) / "report.md").read_text()

    # Stdin resume preserves backticks, $ and quotes unchanged.
    log = tmp / "fake_log.json"
    r = sh(sys.executable, HERE / "delegate.py", "resume", run, "-", cwd=tmp, input=nasty, FAKE_LOG=str(log), **env)
    assert r.returncode == 0, r.stderr
    assert sh(sys.executable, HERE / "delegate.py", "wait", r.stdout.strip(), **env).returncode == 0
    rec = json.loads(log.read_text())
    assert nasty in rec["prompt"]

    # Legacy meta.json without read_only counts as writable on resume.
    meta_path = Path(run) / "meta.json"
    meta_data = json.loads(meta_path.read_text())
    meta_data.pop("read_only", None)
    meta_path.write_text(json.dumps(meta_data))
    r = sh(sys.executable, HERE / "delegate.py", "resume", run, "follow up", cwd=tmp, FAKE_LOG=str(log), **env)
    assert r.returncode == 0, r.stderr
    assert sh(sys.executable, HERE / "delegate.py", "wait", r.stdout.strip(), **env).returncode == 0
    rec = json.loads(log.read_text())
    assert 'sandbox_mode="workspace-write"' in rec["argv"]
    assert "Edit files in place" in rec["prompt"]
    assert "--skip-git-repo-check" not in rec["argv"]

    # --read-only refuses --network and --project-mcp before launch.
    for bad_flag in ("--network", "--project-mcp"):
        r = sh(sys.executable, HERE / "delegate.py", "--read-only", bad_flag, "plan", "plan.md", cwd=repo, **env)
        assert r.returncode != 0, f"expected refusal for {bad_flag}"

    # --read-only flags, guard text, and survival across resume (in Git repo).
    ro_guard = (
        "You cannot change files. Do not save a report and do not print a path. "
        "Return the complete report as your final message. "
        "Hard guardrail: never run git add, commit, branch, checkout, switch, stash, reset, rebase, push or worktree."
    )
    r = sh(sys.executable, HERE / "delegate.py", "--read-only", "plan", "plan.md",
           cwd=repo, FAKE_MODE="nowrite", FAKE_LOG=str(log), **env)
    assert r.returncode == 0, r.stderr
    ro_run = r.stdout.strip()
    w = sh(sys.executable, HERE / "delegate.py", "wait", ro_run, **env)
    assert w.returncode == 0, w.stdout + w.stderr
    rec = json.loads(log.read_text())
    assert rec["argv"][rec["argv"].index("-s") + 1] == "read-only"
    assert "--skip-git-repo-check" in rec["argv"]
    assert ro_guard in rec["prompt"] and "Edit files in place" not in rec["prompt"]
    assert (Path(ro_run) / "before.json").exists()
    assert json.loads((Path(ro_run) / "meta.json").read_text()).get("read_only") is True

    # Resumed --read-only run stays read-only and keeps replacement guard.
    r = sh(sys.executable, HERE / "delegate.py", "resume", ro_run, "-",
           cwd=tmp, input=nasty, FAKE_MODE="nowrite", FAKE_LOG=str(log), **env)
    assert r.returncode == 0, r.stderr
    ro_res = r.stdout.strip()
    w = sh(sys.executable, HERE / "delegate.py", "wait", ro_res, **env)
    assert w.returncode == 0, w.stdout + w.stderr
    rec = json.loads(log.read_text())
    assert 'sandbox_mode="read-only"' in rec["argv"]
    assert "--skip-git-repo-check" in rec["argv"]
    assert ro_guard in rec["prompt"] and "Edit files in place" not in rec["prompt"]
    assert nasty in rec["prompt"]

    # plan and skill work in a non-Git folder with --read-only.
    nongit = tmp / "nongit"
    nongit.mkdir()
    (nongit / "plan.md").write_text("some plan")
    for form_args in (
        ("--read-only", "--project", str(nongit), "plan", str(nongit / "plan.md")),
        ("--read-only", "--project", str(nongit), "skill", "request-plan-review", str(nongit / "plan.md")),
    ):
        r = sh(sys.executable, HERE / "delegate.py", *form_args,
               cwd=tmp, FAKE_MODE="nowrite", FAKE_LOG=str(log), **env)
        assert r.returncode == 0, (form_args, r.stderr)
        ng_run = r.stdout.strip()
        w = sh(sys.executable, HERE / "delegate.py", "wait", ng_run, **env)
        assert w.returncode == 0, (form_args, w.stdout + w.stderr)
        assert not (Path(ng_run) / "before.json").exists()
        assert "PASS git: not a repository, not checked" in (Path(ng_run) / "validate.txt").read_text()
        rec = json.loads(log.read_text())
        assert ro_guard in rec["prompt"] and "Edit files in place" not in rec["prompt"]
        # Resume in non-Git folder also works and stays read-only.
        r2 = sh(sys.executable, HERE / "delegate.py", "resume", ng_run, "-",
                cwd=tmp, input="re-review check", FAKE_MODE="nowrite", FAKE_LOG=str(log), **env)
        assert r2.returncode == 0, r2.stderr
        ng_res = r2.stdout.strip()
        w2 = sh(sys.executable, HERE / "delegate.py", "wait", ng_res, **env)
        assert w2.returncode == 0, w2.stdout + w2.stderr
        assert not (Path(ng_res) / "before.json").exists()
        assert "PASS git: not a repository, not checked" in (Path(ng_res) / "validate.txt").read_text()

    # resume --read-only on a writable run switches it to read-only and persists in meta.json.
    r = sh(sys.executable, HERE / "delegate.py", "resume", "--read-only", run, "switch to read-only",
           cwd=tmp, FAKE_MODE="nowrite", FAKE_LOG=str(log), **env)
    assert r.returncode == 0, r.stderr
    switched = r.stdout.strip()
    w = sh(sys.executable, HERE / "delegate.py", "wait", switched, **env)
    assert w.returncode == 0, w.stdout + w.stderr
    rec = json.loads(log.read_text())
    assert 'sandbox_mode="read-only"' in rec["argv"]
    assert "--skip-git-repo-check" in rec["argv"]
    assert ro_guard in rec["prompt"] and "Edit files in place" not in rec["prompt"]
    assert json.loads((Path(switched) / "meta.json").read_text()).get("read_only") is True

    # A read-only run can never become writable on a later resume.
    r = sh(sys.executable, HERE / "delegate.py", "resume", switched, "still read-only",
           cwd=tmp, FAKE_MODE="nowrite", FAKE_LOG=str(log), **env)
    assert r.returncode == 0, r.stderr
    still_ro = r.stdout.strip()
    w = sh(sys.executable, HERE / "delegate.py", "wait", still_ro, **env)
    assert w.returncode == 0, w.stdout + w.stderr
    rec = json.loads(log.read_text())
    assert 'sandbox_mode="read-only"' in rec["argv"]
    assert "--skip-git-repo-check" in rec["argv"]
    assert ro_guard in rec["prompt"] and "Edit files in place" not in rec["prompt"]
    assert json.loads((Path(still_ro) / "meta.json").read_text()).get("read_only") is True
print("ok")
