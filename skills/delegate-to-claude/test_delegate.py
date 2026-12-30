#!/usr/bin/env python3
"""python3 test_delegate.py  (tests the delegate.py beside it with a fake claude on PATH; no network, no quota)"""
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
    print(
        "-p --setting-sources --strict-mcp-config --disable-slash-commands --output-format "
        "--model --effort --resume --permission-mode --tools --allowedTools "
        "--disallowedTools --settings --append-system-prompt"
    )
    sys.exit()
prompt = sys.stdin.read()
mode = os.environ.get("FAKE_MODE", "")
if os.environ.get("FAKE_LOG"):
    pathlib.Path(os.environ["FAKE_LOG"]).write_text(json.dumps({"argv": a, "prompt": prompt}))
if mode != "nowrite":
    pathlib.Path("chosen.txt").write_text(f"{'--model' in a} {'--effort' in a}")
    pathlib.Path("made.txt").write_text(prompt)
    pathlib.Path("dirty.txt").write_text("child")
if mode == "commit":
    os.system("git add -A && git -c user.name=t -c user.email=noreply@example.com commit -qm x")
if mode.startswith("git "):
    os.system(mode)
if mode == "signedout":
    print("Error: not logged in", file=sys.stderr)
    sys.exit(1)
if mode == "badjson":
    print("not valid json")
    sys.exit(0)
if mode == "empty":
    print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "session_id": "s1", "result": ""}))
    sys.exit(0)
denials = []
if mode == "refused":
    denials = [
        {"tool_name": "Bash", "tool_input": {"command": "git status && ls"}},
        {"tool_name": "Write", "tool_input": {"file_path": "/tmp/out.md"}},
    ]
is_err = mode == "is_error"
sub = "error" if mode == "fail" else "success"
print(json.dumps({
    "type": "result",
    "subtype": sub,
    "is_error": is_err,
    "session_id": "s1",
    "result": "done \u201cverbatim\u201d",
    "permission_denials": denials,
}))
'''


def sh(*cmd, cwd=None, input=None, **env):
    return subprocess.run(cmd, cwd=cwd, input=input, capture_output=True, text=True, env={**os.environ, **env})


with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)
    (tmp / "bin").mkdir()
    (tmp / "bin/claude").write_text(FAKE)
    (tmp / "bin/claude").chmod(0o755)
    env = {"PATH": f"{tmp / 'bin'}:{os.environ['PATH']}"}
    log = tmp / "fake_log.json"

    def make_repo(name):
        repo = tmp / name
        repo.mkdir()
        for c in (["init", "-q"], ["-c", "user.name=t", "-c", "user.email=noreply@example.com", "commit", "-q", "--allow-empty", "-m", "i"]):
            sh("git", *c, cwd=repo)
        (repo / "dirty.txt").write_text("mine")
        (repo / "staged.txt").write_text("mine")
        sh("git", "add", "staged.txt", cwd=repo)
        (repo / "plan.md").write_text("do it")
        return repo

    def go(*args, mode="", n=[0], extra_env=None):
        n[0] += 1
        repo = make_repo(f"repo{n[0]}")
        run_env = {**env, "FAKE_MODE": mode, "FAKE_LOG": str(log), **(extra_env or {})}
        r = sh(sys.executable, HERE / "delegate.py", *args, cwd=repo, **run_env)
        assert r.returncode == 0, r.stderr
        run = r.stdout.strip()
        w = sh(sys.executable, HERE / "delegate.py", "wait", run, **env)
        return repo, run, w

    SANDBOX_SETTINGS = {
        "sandbox": {
            "enabled": True,
            "autoAllowBashIfSandboxed": True,
            "allowUnsandboxedCommands": False,
            "failIfUnavailable": True,
        }
    }
    allowed_ro = (
        "Read,Grep,Glob,"
        "Bash(git diff:*),Bash(git log:*),Bash(git show:*),Bash(git merge-base:*),"
        "Bash(git rev-parse:*),Bash(git status:*),Bash(git ls-files:*),Bash(ls:*)"
    )

    # Basic writable plan run and exact writable flags.
    repo, run, w = go("plan", "plan.md")
    assert w.returncode == 0, w.stdout + w.stderr
    assert w.stdout.startswith("done \u201cverbatim\u201d\n")
    assert "new: made.txt" in w.stdout and "changed (already dirty): dirty.txt" in w.stdout and "INCOMPLETE" not in w.stdout
    prompt = (repo / "made.txt").read_text()
    assert str(repo.resolve() / "plan.md") in prompt and "never run git add" in prompt
    assert "<plan>" not in prompt
    assert "Read and follow the project's agent instruction files." in prompt
    assert (repo / "chosen.txt").read_text() == "False False" and "claude default" in w.stdout
    assert f"Resume: delegate-to-claude resume {Path(run).resolve()} -  (send the message on stdin with a quoted heredoc)" in w.stdout
    assert "outside_reads" not in json.loads((Path(run) / "meta.json").read_text())

    rec = json.loads(log.read_text())
    argv = rec["argv"]
    assert argv[:8] == ["-p", "--setting-sources", "", "--strict-mcp-config", "--disable-slash-commands", "--output-format", "json", "--permission-mode"]
    assert argv[argv.index("--permission-mode") + 1] == "acceptEdits"
    assert argv[argv.index("--tools") + 1] == "Read,Grep,Glob,Bash,Edit,Write"
    assert argv[argv.index("--allowedTools") + 1] == "Read,Grep,Glob"
    settings = json.loads(argv[argv.index("--settings") + 1])
    assert settings == SANDBOX_SETTINGS
    disallowed = argv[argv.index("--disallowedTools") + 1]
    assert disallowed == (
        "Bash(git add:*),Bash(git commit:*),Bash(git push:*),Bash(git reset:*),"
        "Bash(git stash:*),Bash(git checkout:*),Bash(git switch:*),"
        "Bash(git branch:*),Bash(git rebase:*),Bash(git worktree:*)"
    )

    # Model, effort, and --web on writable run (new and resumed).
    chosen, web_run, w = go("--model", "sonnet", "--effort", "low", "--web", "plan", "plan.md")
    assert w.returncode == 0 and (chosen / "chosen.txt").read_text() == "True True", w.stdout
    rec = json.loads(log.read_text())
    assert rec["argv"][rec["argv"].index("--model") + 1] == "sonnet"
    assert rec["argv"][rec["argv"].index("--effort") + 1] == "low"
    assert rec["argv"][rec["argv"].index("--tools") + 1] == "Read,Grep,Glob,Bash,Edit,Write,WebSearch,WebFetch"
    assert rec["argv"][rec["argv"].index("--allowedTools") + 1] == "Read,Grep,Glob,WebSearch,WebFetch"
    assert json.loads(rec["argv"][rec["argv"].index("--settings") + 1]) == SANDBOX_SETTINGS

    r = sh(sys.executable, HERE / "delegate.py", "resume", web_run, "follow up", cwd=tmp, FAKE_LOG=str(log), **env)
    assert r.returncode == 0, r.stderr
    assert sh(sys.executable, HERE / "delegate.py", "wait", r.stdout.strip(), **env).returncode == 0
    rec = json.loads(log.read_text())
    assert rec["argv"][rec["argv"].index("--allowedTools") + 1] == "Read,Grep,Glob,WebSearch,WebFetch"
    assert json.loads(rec["argv"][rec["argv"].index("--settings") + 1]) == SANDBOX_SETTINGS

    # Quotes, $ and backticks reach the child unchanged on positional and stdin resume.
    nasty = 'a "b" $HOME `id` \'c\''
    r = sh(sys.executable, HERE / "delegate.py", "resume", run, nasty, cwd=tmp, FAKE_LOG=str(log), **env)
    assert r.returncode == 0, r.stderr
    assert sh(sys.executable, HERE / "delegate.py", "wait", r.stdout.strip(), **env).returncode == 0
    rec = json.loads(log.read_text())
    assert nasty in rec["prompt"] and rec["argv"][rec["argv"].index("--resume") + 1] == "s1"
    assert rec["argv"][rec["argv"].index("--allowedTools") + 1] == "Read,Grep,Glob"
    assert json.loads(rec["argv"][rec["argv"].index("--settings") + 1]) == SANDBOX_SETTINGS

    r = sh(sys.executable, HERE / "delegate.py", "resume", run, "-", cwd=tmp, input=nasty, FAKE_LOG=str(log), **env)
    assert r.returncode == 0, r.stderr
    assert sh(sys.executable, HERE / "delegate.py", "wait", r.stdout.strip(), **env).returncode == 0
    rec = json.loads(log.read_text())
    assert nasty in rec["prompt"]
    assert rec["argv"][rec["argv"].index("--allowedTools") + 1] == "Read,Grep,Glob"

    # Legacy meta.json without read_only and with outside_reads counts as writable on resume and passes no Read(...) rule.
    meta_path = Path(run) / "meta.json"
    meta_data = json.loads(meta_path.read_text())
    meta_data.pop("read_only", None)
    meta_data["outside_reads"] = ["/tmp/old-outside.md"]
    meta_path.write_text(json.dumps(meta_data))
    r = sh(sys.executable, HERE / "delegate.py", "resume", run, "follow up", cwd=tmp, FAKE_LOG=str(log), **env)
    assert r.returncode == 0, r.stderr
    assert sh(sys.executable, HERE / "delegate.py", "wait", r.stdout.strip(), **env).returncode == 0
    rec = json.loads(log.read_text())
    assert rec["argv"][rec["argv"].index("--permission-mode") + 1] == "acceptEdits"
    assert rec["argv"][rec["argv"].index("--allowedTools") + 1] == "Read,Grep,Glob"
    assert json.loads(rec["argv"][rec["argv"].index("--settings") + 1]) == SANDBOX_SETTINGS
    assert not any("Read(" in arg for arg in rec["argv"])
    assert "Edit files in place" in rec["prompt"]

    # Git violations mark writable run INCOMPLETE (including staging a file).
    _, _, w = go("plan", "plan.md", mode="commit")
    assert w.returncode == 1 and "HEAD moved" in w.stdout and "verbatim" in w.stdout and w.stdout.startswith("INCOMPLETE")
    for command, want in (
        ("git add dirty.txt", "index changed: dirty.txt"),
        ("git rm -q --cached staged.txt", "index changed: staged.txt"),
        ("git rm -qf --cached staged.txt && echo new > staged.txt && git add staged.txt", "index changed: staged.txt"),
        ("git branch side", "ref changed: refs/heads/side"),
        ("git -c user.name=t -c user.email=noreply@example.com stash -q", "ref changed: refs/stash"),
    ):
        _, _, w = go("plan", "plan.md", mode=command)
        assert w.returncode == 1 and "FAIL git" in w.stdout and want in w.stdout and w.stdout.startswith("INCOMPLETE"), (command, w.stdout)

    # Failure modes: fail subtype, is_error, non-JSON, empty result, signed out.
    for mode, want in (
        ("fail", "FAIL result"),
        ("is_error", "FAIL result"),
        ("badjson", "stdout is not valid JSON"),
        ("empty", "FAIL result"),
        ("signedout", "not signed in"),
    ):
        _, _, w = go("plan", "plan.md", mode=mode)
        assert w.returncode == 1 and want in w.stdout and w.stdout.startswith("INCOMPLETE"), (mode, w.stdout)

    # Writable run fails INCOMPLETE on refused actions and names them in a FAIL check.
    _, _, w = go("plan", "plan.md", mode="refused")
    assert w.returncode == 1, w.stdout
    assert w.stdout.startswith("INCOMPLETE")
    assert "FAIL refused:" in w.stdout
    assert "Bash: git status && ls" in w.stdout and "Write: /tmp/out.md" in w.stdout
    assert "Refused:\nBash: git status && ls\nWrite: /tmp/out.md" in w.stdout

    # Outside plan file: allowed via --allowedTools (not --settings permissions.allow), not inlined.
    # Path has spaces, commas, parentheses, brackets and non-ASCII characters.
    tricky_dir = tmp / "vault notes (x), [1]"
    tricky_dir.mkdir()
    outside_plan = tricky_dir / "café plan (v2), [final].md"
    outside_plan.write_text("implement this plan", encoding="utf-8")
    outside_resolved = outside_plan.resolve()
    out_repo = make_repo("outside_plan_repo")
    r = sh(sys.executable, HERE / "delegate.py", "plan", str(outside_plan),
           cwd=out_repo, FAKE_LOG=str(log), **env)
    assert r.returncode == 0, r.stderr
    out_run = r.stdout.strip()
    w = sh(sys.executable, HERE / "delegate.py", "wait", out_run, **env)
    assert w.returncode == 0, w.stdout + w.stderr
    rec = json.loads(log.read_text())
    assert rec["argv"][rec["argv"].index("--allowedTools") + 1] == "Read,Grep,Glob"
    assert json.loads(rec["argv"][rec["argv"].index("--settings") + 1]) == SANDBOX_SETTINGS
    assert "outside_reads" not in json.loads((Path(out_run) / "meta.json").read_text())
    assert f"Plan: {outside_resolved}\n" in rec["prompt"]
    assert "<plan>" not in rec["prompt"] and "</plan>" not in rec["prompt"]

    # Resumed writable run keeps only sandbox settings and passes --allowedTools Read,Grep,Glob.
    r = sh(sys.executable, HERE / "delegate.py", "resume", out_run, "continue",
           cwd=tmp, FAKE_LOG=str(log), **env)
    assert r.returncode == 0, r.stderr
    out_res = r.stdout.strip()
    w = sh(sys.executable, HERE / "delegate.py", "wait", out_res, **env)
    assert w.returncode == 0, w.stdout + w.stderr
    rec = json.loads(log.read_text())
    assert rec["argv"][rec["argv"].index("--allowedTools") + 1] == "Read,Grep,Glob"
    assert json.loads(rec["argv"][rec["argv"].index("--settings") + 1]) == SANDBOX_SETTINGS
    assert "outside_reads" not in json.loads((Path(out_res) / "meta.json").read_text())

    # Read-only run with outside plan never passes --settings, keeps --allowedTools unchanged, and does not inline.
    r = sh(sys.executable, HERE / "delegate.py", "--read-only", "plan", str(outside_plan),
           cwd=out_repo, FAKE_MODE="nowrite", FAKE_LOG=str(log), **env)
    assert r.returncode == 0, r.stderr
    w = sh(sys.executable, HERE / "delegate.py", "wait", r.stdout.strip(), **env)
    assert w.returncode == 0, w.stdout + w.stderr
    rec = json.loads(log.read_text())
    assert "--settings" not in rec["argv"]
    assert rec["argv"][rec["argv"].index("--allowedTools") + 1] == allowed_ro
    assert f"Plan: {outside_resolved}\n" in rec["prompt"]
    assert "<plan>" not in rec["prompt"]

    # Outside plan with special characters \ [ ] * ? { } passes the path unchanged in the prompt.
    special_plan = tmp / r"p\a[b]*?{c}.md"
    special_plan.write_text("special", encoding="utf-8")
    special_resolved = str(special_plan.resolve())
    r = sh(sys.executable, HERE / "delegate.py", "plan", str(special_plan),
           cwd=out_repo, FAKE_MODE="nowrite", FAKE_LOG=str(log), **env)
    assert r.returncode == 0, r.stderr
    assert sh(sys.executable, HERE / "delegate.py", "wait", r.stdout.strip(), **env).returncode == 0
    rec = json.loads(log.read_text())
    assert rec["argv"][rec["argv"].index("--allowedTools") + 1] == "Read,Grep,Glob"
    assert json.loads(rec["argv"][rec["argv"].index("--settings") + 1]) == SANDBOX_SETTINGS
    assert not any("Read(" in arg for arg in rec["argv"])
    assert f"Plan: {special_resolved}\n" in rec["prompt"]

    r = sh(sys.executable, HERE / "delegate.py", "--read-only", "plan", str(special_plan),
           cwd=out_repo, FAKE_MODE="nowrite", FAKE_LOG=str(log), **env)
    assert r.returncode == 0, r.stderr
    assert sh(sys.executable, HERE / "delegate.py", "wait", r.stdout.strip(), **env).returncode == 0
    rec = json.loads(log.read_text())
    assert "--settings" not in rec["argv"]
    assert rec["argv"][rec["argv"].index("--allowedTools") + 1] == allowed_ro
    assert f"Plan: {special_resolved}\n" in rec["prompt"]

    # Non-Git folder fails without --read-only for both plan and skill.
    (tmp / "plan.md").write_text("x")
    r = sh(sys.executable, HERE / "delegate.py", "plan", "plan.md", cwd=tmp, **env)
    assert r.returncode and "not a git repository root" in r.stderr
    r = sh(sys.executable, HERE / "delegate.py", "skill", "request-plan-review", "plan.md", cwd=tmp, **env)
    assert r.returncode and "not a git repository root" in r.stderr

    # Exact read-only flags, guard text, --web, and survival across resume.
    ro_guard = (
        "You cannot change files. Do not save a report and do not print a path. "
        "Return the complete report as your final message. "
        "Hard guardrail: never run git add, commit, branch, checkout, switch, stash, reset, rebase, push or worktree."
    )
    sys_prompt_ro = (
        "Run exactly one command in each Bash call, with no `;`, `&&`, `|` or `$(...)`. "
        "The only Git commands that you can run are `git diff`, `git log`, `git show`, "
        "`git merge-base`, `git rev-parse`, `git status` and `git ls-files`. "
        "To find the base branch, use `git rev-parse`. "
        "If a command is refused, run the allowed commands one at a time."
    )
    r = sh(sys.executable, HERE / "delegate.py", "--read-only", "plan", "plan.md",
           cwd=repo, FAKE_MODE="nowrite", FAKE_LOG=str(log), **env)
    assert r.returncode == 0, r.stderr
    ro_run = r.stdout.strip()
    w = sh(sys.executable, HERE / "delegate.py", "wait", ro_run, **env)
    assert w.returncode == 0, w.stdout + w.stderr
    rec = json.loads(log.read_text())
    argv = rec["argv"]
    assert argv[argv.index("--permission-mode") + 1] == "dontAsk"
    assert argv[argv.index("--tools") + 1] == "Read,Grep,Glob,Bash"
    assert argv[argv.index("--allowedTools") + 1] == allowed_ro
    assert argv[argv.index("--disallowedTools") + 1] == "Bash(git * --output*)"
    assert argv[argv.index("--append-system-prompt") + 1] == sys_prompt_ro
    assert "--settings" not in argv
    assert ro_guard in rec["prompt"] and "Edit files in place" not in rec["prompt"]
    assert (Path(ro_run) / "before.json").exists()
    assert json.loads((Path(ro_run) / "meta.json").read_text()).get("read_only") is True

    # Read-only run lists refused commands under Refused: and does not fail.
    r = sh(sys.executable, HERE / "delegate.py", "--read-only", "plan", "plan.md",
           cwd=repo, FAKE_MODE="refused", FAKE_LOG=str(log), **env)
    assert r.returncode == 0, r.stderr
    w = sh(sys.executable, HERE / "delegate.py", "wait", r.stdout.strip(), **env)
    assert w.returncode == 0, w.stdout
    assert "INCOMPLETE" not in w.stdout
    assert "Refused:\nBash: git status && ls\nWrite: /tmp/out.md" in w.stdout

    # --read-only with --web adds WebSearch,WebFetch to --tools and --allowedTools.
    r = sh(sys.executable, HERE / "delegate.py", "--read-only", "--web", "plan", "plan.md",
           cwd=repo, FAKE_MODE="nowrite", FAKE_LOG=str(log), **env)
    assert r.returncode == 0, r.stderr
    assert sh(sys.executable, HERE / "delegate.py", "wait", r.stdout.strip(), **env).returncode == 0
    rec = json.loads(log.read_text())
    assert rec["argv"][rec["argv"].index("--tools") + 1] == "Read,Grep,Glob,Bash,WebSearch,WebFetch"
    assert rec["argv"][rec["argv"].index("--allowedTools") + 1] == f"{allowed_ro},WebSearch,WebFetch"

    # Resumed --read-only run stays read-only, keeps replacement guard, and ignores legacy outside_reads.
    ro_meta_path = Path(ro_run) / "meta.json"
    ro_meta_data = json.loads(ro_meta_path.read_text())
    ro_meta_data["outside_reads"] = ["/tmp/old-ro-outside.md"]
    ro_meta_path.write_text(json.dumps(ro_meta_data))
    r = sh(sys.executable, HERE / "delegate.py", "resume", ro_run, "-",
           cwd=tmp, input=nasty, FAKE_MODE="nowrite", FAKE_LOG=str(log), **env)
    assert r.returncode == 0, r.stderr
    ro_res = r.stdout.strip()
    w = sh(sys.executable, HERE / "delegate.py", "wait", ro_res, **env)
    assert w.returncode == 0, w.stdout + w.stderr
    rec = json.loads(log.read_text())
    assert rec["argv"][rec["argv"].index("--permission-mode") + 1] == "dontAsk"
    assert rec["argv"][rec["argv"].index("--allowedTools") + 1] == allowed_ro
    assert "--settings" not in rec["argv"]
    assert not any("Read(" in arg for arg in rec["argv"])
    assert rec["argv"][rec["argv"].index("--resume") + 1] == "s1"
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
        assert "--settings" not in rec["argv"]
        assert rec["argv"][rec["argv"].index("--allowedTools") + 1] == allowed_ro
        assert ro_guard in rec["prompt"] and "Edit files in place" not in rec["prompt"]

    # Three places for a named skill: .claude/skills -> .agents/skills -> sibling.
    skill_repo = make_repo("skill_repo")
    # 3. Sibling fallback (request-plan-review exists beside delegate-to-claude, outside skill_repo).
    # Prompt points to the SKILL.md path; --settings holds only sandbox settings and --allowedTools is Read,Grep,Glob.
    r = sh(sys.executable, HERE / "delegate.py", "skill", "request-plan-review", "plan.md",
           cwd=skill_repo, FAKE_MODE="nowrite", FAKE_LOG=str(log), **env)
    assert r.returncode == 0, r.stderr
    sib_run = r.stdout.strip()
    assert sh(sys.executable, HERE / "delegate.py", "wait", sib_run, **env).returncode == 0
    rec = json.loads(log.read_text())
    sibling_path = (HERE.parent / "request-plan-review" / "SKILL.md").resolve()
    assert f"Read `{sibling_path}` and follow it. Arguments: plan.md" in rec["prompt"]
    assert "<skill>" not in rec["prompt"] and "</skill>" not in rec["prompt"]
    assert "Read and follow the project's agent instruction files." in rec["prompt"]
    assert rec["argv"][rec["argv"].index("--allowedTools") + 1] == "Read,Grep,Glob"
    assert json.loads(rec["argv"][rec["argv"].index("--settings") + 1]) == SANDBOX_SETTINGS
    assert "outside_reads" not in json.loads((Path(sib_run) / "meta.json").read_text())

    r = sh(sys.executable, HERE / "delegate.py", "resume", sib_run, "follow up",
           cwd=tmp, FAKE_MODE="nowrite", FAKE_LOG=str(log), **env)
    assert r.returncode == 0, r.stderr
    sib_res = r.stdout.strip()
    assert sh(sys.executable, HERE / "delegate.py", "wait", sib_res, **env).returncode == 0
    rec = json.loads(log.read_text())
    assert rec["argv"][rec["argv"].index("--allowedTools") + 1] == "Read,Grep,Glob"
    assert json.loads(rec["argv"][rec["argv"].index("--settings") + 1]) == SANDBOX_SETTINGS
    assert "outside_reads" not in json.loads((Path(sib_res) / "meta.json").read_text())

    # 2. .agents/skills beats sibling.
    agents_skill = skill_repo / ".agents/skills/request-plan-review"
    agents_skill.mkdir(parents=True)
    (agents_skill / "SKILL.md").write_text("# agents version")
    r = sh(sys.executable, HERE / "delegate.py", "skill", "request-plan-review", "plan.md",
           cwd=skill_repo, FAKE_MODE="nowrite", FAKE_LOG=str(log), **env)
    assert r.returncode == 0, r.stderr
    agents_run = r.stdout.strip()
    assert sh(sys.executable, HERE / "delegate.py", "wait", agents_run, **env).returncode == 0
    rec = json.loads(log.read_text())
    assert f"Read `{(agents_skill / 'SKILL.md').resolve()}` and follow it." in rec["prompt"]
    assert "<skill>" not in rec["prompt"]
    assert rec["argv"][rec["argv"].index("--allowedTools") + 1] == "Read,Grep,Glob"
    assert json.loads(rec["argv"][rec["argv"].index("--settings") + 1]) == SANDBOX_SETTINGS
    assert "outside_reads" not in json.loads((Path(agents_run) / "meta.json").read_text())

    # 1. .claude/skills beats .agents/skills (in-project, read by path).
    claude_skill = skill_repo / ".claude/skills/request-plan-review"
    claude_skill.mkdir(parents=True)
    (claude_skill / "SKILL.md").write_text("# claude version")
    r = sh(sys.executable, HERE / "delegate.py", "--read-only", "skill", "request-plan-review", "plan.md",
           cwd=skill_repo, FAKE_MODE="nowrite", FAKE_LOG=str(log), **env)
    assert r.returncode == 0, r.stderr
    assert sh(sys.executable, HERE / "delegate.py", "wait", r.stdout.strip(), **env).returncode == 0
    rec = json.loads(log.read_text())
    assert "--settings" not in rec["argv"]
    assert rec["argv"][rec["argv"].index("--allowedTools") + 1] == allowed_ro
    assert f"Read `{(claude_skill / 'SKILL.md').resolve()}` and follow it." in rec["prompt"]
    assert "<skill>" not in rec["prompt"]

    # resume --read-only on a writable run switches it to read-only and persists in meta.json.
    r = sh(sys.executable, HERE / "delegate.py", "resume", "--read-only", run, "switch to read-only",
           cwd=tmp, FAKE_MODE="nowrite", FAKE_LOG=str(log), **env)
    assert r.returncode == 0, r.stderr
    switched = r.stdout.strip()
    w = sh(sys.executable, HERE / "delegate.py", "wait", switched, **env)
    assert w.returncode == 0, w.stdout + w.stderr
    rec = json.loads(log.read_text())
    assert rec["argv"][rec["argv"].index("--permission-mode") + 1] == "dontAsk"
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
    assert rec["argv"][rec["argv"].index("--permission-mode") + 1] == "dontAsk"
    assert ro_guard in rec["prompt"] and "Edit files in place" not in rec["prompt"]
    assert json.loads((Path(still_ro) / "meta.json").read_text()).get("read_only") is True

print("ok")
