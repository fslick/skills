#!/usr/bin/env python3
"""python3 test_delegate.py  (tests the delegate.py beside it with a fake agy on PATH; no network, no quota)"""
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
    print("-p --model --effort --sandbox --settings --log-file --output-format --conversation", file=sys.stderr); sys.exit()
if a[:2] == ["mcp", "list"]:
    print("No MCP servers configured.")
    sys.exit()
if a[:1] == ["models"]: print("gemini-helium-low\tGemini Helium (Low)"); sys.exit()
prompt = a[a.index("-p") + 1]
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
if mode == "noid": del reply["conversation_id"]
print(json.dumps(reply))
'''


def sh(*cmd, cwd=None, **env):
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, env={**os.environ, **env})


with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)
    (tmp / "bin").mkdir()
    (tmp / "bin/agy").write_text(FAKE)
    (tmp / "bin/agy").chmod(0o755)
    env = {"PATH": f"{tmp / 'bin'}:{os.environ['PATH']}"}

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
    chosen, _, w = go("--model", "gemini-helium-low", "--effort", "low", "plan", "plan.md")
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
    for mode in ("fallback", "early", "earlysame", "late"):
        _, _, w = go("--model", "gemini-helium-low", "plan", "plan.md", mode=mode)
        assert w.returncode == 1 and "FAIL model" in w.stdout, (mode, w.stdout)
    for mode, want in (("fail", "FAIL"), ("signedout", "not signed in")):
        _, _, w = go("plan", "plan.md", mode=mode)
        assert w.returncode == 1 and want in w.stdout and w.stdout.startswith("INCOMPLETE"), (mode, w.stdout)
    for mode in ("noid", "emptyid"):
        _, _, w = go("plan", "plan.md", mode=mode)
        assert w.returncode == 1 and "FAIL session" in w.stdout, (mode, w.stdout)
    (tmp / "plan.md").write_text("x")
    r = sh(sys.executable, HERE / "delegate.py", "plan", "plan.md", cwd=tmp, **env)
    assert r.returncode and "not a git repository root" in r.stderr
print("ok")
