#!/usr/bin/env python3
"""python3 test_delegate.py  (tests the delegate.py beside it with a fake agy on PATH; no network, no quota)"""
import json
import os
import subprocess
import sys
import tempfile
from contextlib import ExitStack
from pathlib import Path

HERE = Path(__file__).resolve().parent

FAKE = r'''#!/usr/bin/env python3
import json, os, pathlib, sys
a = sys.argv[1:]
if "--help" in a:
    print("-p --model --effort --sandbox --settings --log-file --output-format --conversation --add-dir", file=sys.stderr); sys.exit()
if a[:2] == ["mcp", "list"]:
    print("No MCP servers configured.")
    sys.exit()
if a[:1] == ["models"]: print("gemini-helium-low\tGemini Helium (Low)"); sys.exit()
prompt = a[a.index("-p") + 1]
pathlib.Path("args.json").write_text(json.dumps(a))
mode = os.environ.get("FAKE_MODE", "")
pathlib.Path("chosen.txt").write_text(f"{"--model" in a} {"--effort" in a}")
pathlib.Path("made.txt").write_text(prompt); pathlib.Path("dirty.txt").write_text("child")
if mode == "commit": os.system("git add -A && git -c user.name=t -c user.email=noreply@example.com commit -qm x")
if mode.startswith("git "): os.system(mode)
if mode == "signedout": print("Error: not logged in", file=sys.stderr); sys.exit(1)
# Saved log lines, in the shape agy 1.6.4 writes them.
resolve = "I1226 02:33:57.055410       1 model_resolver.go:107] Resolving model gemini-helium-low\n"
def override(label): return f'I1226 02:33:57.055557       1 model_config_manager.go:507] Propagating selected model override to backend: label="{label}"\n'
good, other = override("Gemini Helium (Low)"), override("Other")
log = {"fallback": [resolve, other], "early": [other, resolve, good], "earlysame": [good, resolve, good],
       "late": [resolve, good, other]}.get(mode, [resolve, good])
pathlib.Path(a[a.index("--log-file") + 1]).write_text("".join(log))
reply = {"status": "SUCCESS", "conversation_id": "" if mode == "emptyid" else "t1", "response": "" if mode == "fail" else "done \u201cverbatim\u201d",
         "denied_actions": ["mcp(x/y)"] if mode == "fail" else []}
if mode.startswith("deny"):
    transcript = pathlib.Path.home() / ".gemini/antigravity-cli/brain/t1/.system_generated/logs/transcript_full.jsonl"
    reply.update(response="", denied_actions=["command" if mode == "deny-command" else "write_file"])
    if mode != "deny-missing":
        transcript.parent.mkdir(parents=True, exist_ok=True)
        target = {"deny-command": 'command(curl -H "Authorization: Bearer abcdefghijklmnop")',
                  "deny-again": "write_file(/private/tmp/x/second.md)"}.get(mode, "write_file(/private/tmp/x/handoff.md)")
        error = 'permission check failed for write_file "/tmp/x/handoff.md": user denied permission for ' + target
        with transcript.open("a") as log:
            print("invalid JSON" if mode == "deny-invalid" else json.dumps({"error": error}), file=log)
if mode == "noid": del reply["conversation_id"]
print(json.dumps(reply))
'''


def sh(*cmd, cwd=None, **env):
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, env={**os.environ, **env})


with tempfile.TemporaryDirectory() as tmp, ExitStack() as cleanup:
    tmp = Path(tmp)
    (tmp / "bin").mkdir()
    (tmp / "bin/agy").write_text(FAKE)
    (tmp / "bin/agy").chmod(0o755)
    env = {"PATH": f"{tmp / 'bin'}:{os.environ['PATH']}", "HOME": str(tmp)}
    scratches = set()

    def launch(repo, *args, mode=""):
        r = sh(sys.executable, HERE / "delegate.py", *args, cwd=repo, FAKE_MODE=mode, **env)
        assert r.returncode == 0, r.stderr
        run = Path(r.stdout.strip())
        scratch = json.loads((run / "meta.json").read_text()).get("scratch")
        if scratch and scratch not in scratches:
            folder = Path(scratch)
            assert folder.parent == Path("/tmp").resolve() and folder.name.startswith("delegate-agy-scratch.")
            cleanup.callback(folder.rmdir)
            scratches.add(scratch)
        return run, sh(sys.executable, HERE / "delegate.py", "wait", run, **env)

    def check_scratch(repo, run, w):
        args = json.loads((repo / "args.json").read_text())
        assert args.count("--add-dir") == 1
        scratch = args[args.index("--add-dir") + 1]
        folder = Path(scratch)
        assert folder.is_dir() and scratch == str(folder.resolve())
        assert not folder.is_relative_to(run.resolve())
        assert scratch in (repo / "made.txt").read_text()
        assert json.loads((run / "meta.json").read_text())["scratch"] == scratch
        assert json.loads(w.stdout.split("Run: ")[-1].splitlines()[1])["scratch"] == scratch
        return scratch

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
        if args[0] == "skill":
            skill = repo / ".agents/skills/synth"
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_text("do it")
        run, w = launch(repo, *args, mode=mode)
        return repo, run, w

    repo, run, w = go("plan", "plan.md")
    assert w.returncode == 0, w.stdout + w.stderr
    assert w.stdout.startswith("done \u201cverbatim\u201d\n")
    scratch = check_scratch(repo, run, w)
    assert "new: made.txt" in w.stdout and "changed (already dirty): dirty.txt" in w.stdout and "INCOMPLETE" not in w.stdout
    prompt = (repo / "made.txt").read_text()
    assert str(repo.resolve() / "plan.md") in prompt and "never run git add" in prompt
    # No pinned defaults: the CLI gets a model or effort only when the caller names one.
    assert (repo / "chosen.txt").read_text() == "False False" and " default" in w.stdout
    chosen, _, w = go("--model", "gemini-helium-low", "--effort", "low", "plan", "plan.md")
    assert w.returncode == 0 and (chosen / "chosen.txt").read_text() == "True True", w.stdout
    # Quotes, $ and backticks reach the child unchanged; the report is a record.
    nasty = 'a "b" $HOME `id` \'c\''
    resumed, w = launch(tmp, "resume", run, nasty)
    assert w.returncode == 0 and check_scratch(repo, resumed, w) == scratch
    assert nasty in (repo / "made.txt").read_text()

    meta = run / "meta.json"
    original = json.loads(meta.read_text())
    deleted = tmp / "deleted"
    deleted.mkdir()
    deleted.rmdir()
    for value in (None, "", str(deleted)):
        prior = original.copy()
        if value is None:
            del prior["scratch"]
        else:
            prior["scratch"] = value
        meta.write_text(json.dumps(prior))
        previous = scratches.copy()
        resumed, w = launch(tmp, "resume", run, "continue")
        assert w.returncode == 0 and check_scratch(repo, resumed, w) not in previous

    repo, run, w = go("skill", "synth")
    assert w.returncode == 0 and check_scratch(repo, run, w) != scratch
    assert "--settings" not in json.loads((repo / "args.json").read_text())

    _, _, w = go("plan", "plan.md", mode="commit")
    assert w.returncode == 1 and "HEAD moved" in w.stdout and "verbatim" in w.stdout
    # The baseline has an untracked dirty.txt and a staged staged.txt.
    for command, want in (("git add dirty.txt", "index changed: dirty.txt"), ("git rm -q --cached staged.txt", "index changed: staged.txt"),
                          ("git rm -qf --cached staged.txt && echo new > staged.txt && git add staged.txt", "index changed: staged.txt"),
                          ("git branch side", "ref changed: refs/heads/side"),
                          ("git -c user.name=t -c user.email=noreply@example.com stash -q", "ref changed: refs/stash")):
        _, _, w = go("plan", "plan.md", mode=command)
        assert w.returncode == 1 and "FAIL git" in w.stdout and want in w.stdout, (command, w.stdout)
    for mode in ("fallback", "early", "earlysame", "late"):
        _, _, w = go("--model", "gemini-helium-low", "plan", "plan.md", mode=mode)
        assert w.returncode == 1 and "FAIL model" in w.stdout, (mode, w.stdout)
    for mode, want in (("fail", "FAIL"), ("signedout", "not signed in")):
        _, _, w = go("plan", "plan.md", mode=mode)
        assert w.returncode == 1 and want in w.stdout and w.stdout.startswith("INCOMPLETE"), (mode, w.stdout)
    for mode in ("noid", "emptyid"):
        _, _, w = go("plan", "plan.md", mode=mode)
        assert w.returncode == 1 and "FAIL session" in w.stdout, (mode, w.stdout)

    def failure(w):
        assert w.returncode == 1, w.stderr
        return next(line for line in w.stdout.splitlines() if line.startswith("FAIL result:"))

    for mode in ("deny-missing", "deny-invalid"):
        _, _, w = go("plan", "plan.md", mode=mode)
        assert failure(w) == 'FAIL result: status SUCCESS, denied ["write_file"]'
    _, run, w = go("plan", "plan.md", mode="deny")
    assert "last denied: write_file(/private/tmp/x/handoff.md)" in failure(w)
    _, w = launch(tmp, "resume", run, "continue", mode="deny-again")
    assert "last denied: write_file(/private/tmp/x/second.md)" in failure(w) and "handoff.md" not in w.stdout
    _, _, w = go("plan", "plan.md", mode="deny-command")
    assert "[masked]" in failure(w) and "abcdefghijklmnop" not in w.stdout
    (tmp / "plan.md").write_text("x")
    r = sh(sys.executable, HERE / "delegate.py", "plan", "plan.md", cwd=tmp, **env)
    assert r.returncode and "not a git repository root" in r.stderr
print("ok")
