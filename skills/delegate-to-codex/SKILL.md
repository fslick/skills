---
name: delegate-to-codex
description: Delegate a task that can edit files to Codex CLI. Use for a plan to implement, a named skill to run, or a follow-up to a prior delegate-to-codex run.
argument-hint: "'plan <path>', 'skill <name> [args]', or 'resume <prior-run-dir> <message>'"
---

# Delegate to Codex

You give one task to a new Codex session. Then you return its final message verbatim. Your only actions are prepare, launch, wait, validate and relay.

Shell rules:

- Run Prepare items 1 to 9 in one bash process. A script is fine. For `resume`, this process runs item 1 and the Resume steps.
- Turn `set -u` off in that process.
- Run every snippet under bash, also when your shell tool uses zsh. For example, use `bash <<'SH'` ... `SH`. In zsh, the arrays in `env.sh` become wrong arguments.
- Run each later snippet in a new `bash` process. Start it with `. "$run/env.sh"`, and work from `$run`.

```
delegate-to-codex plan [options] <path>
delegate-to-codex skill [options] <name> [args]
delegate-to-codex resume <prior-run-dir> <message>
options: [--project <dir>] [--project-mcp] [--network] [--web] [--model <id>] [--effort <level>]
```

Put the options before `<name>` or `<path>`. All text after `<name>` is the args of the skill. Pass these args without changes.

Terms:

- baseline: the status, HEAD and content hashes before the run. They are the `*-before.txt` files in `$run`.
- delta: the changes against the baseline. Validate calculates them.
- violation: HEAD moved, or the index changed. Validate writes each violation to `violations.txt`. Return reports violations for each outcome.
- incomplete: the run did not succeed. A run check in `validate.txt` failed, or the child stopped before the end. Keep the artifacts. The caller decides about a relaunch, with the resume hint.

Codex edits files in place and leaves them unstaged. Keep the sandbox at `workspace-write`. Address a session only by its exact thread ID. Do not use `--dangerously-*`, `--last` or `danger-full-access`.

## Prepare

This step is complete when all of these are true:

- `$run` holds a nonempty `prompt.txt`, `meta.json` and `env.sh`.
- Each baseline file exists. An empty `status-before.txt` is valid.
- The final `jq -e` of item 7 passed.

For `resume`, do item 1. Then go to [Resume](#Resume).

1. Make sure that `codex`, `git` and `jq` are on PATH. Make sure that `--help` lists each flag that the Launch and Resume commands use: `for f in --ignore-rules --json -o -m -C -s -c --disable; do codex exec --help | grep -q -- "$f" || echo "missing $f"; done`. Do the same check for `codex exec resume --help`, without `-C` and `-s`. If a `missing` line appears, stop the run.
2. Find `$project`. It is the `--project` value, or else the current git root. Get the root with `git -C "$dir" rev-parse --show-toplevel`, where `$dir` is the `--project` value or `.`. Stop in these cases:
   - `--project` was given, and `$(cd "$dir" && pwd -P)` is not the same as that root.
   - The `rev-parse --show-toplevel` command fails.
   - `git -C "$project" rev-parse HEAD` fails. Run it on the root, not on the current directory of the caller.

   In each case, report that `$project` is not a repository root with a commit.
3. Take each value from its flag. If the flag is not given, use the default:
   - Model: `gpt-6-luna`.
   - Effort: `high`.
   - `$web`: `disabled`, or `live` with `--web`. Always pass this value, because Codex web search is on when no value is set.
   - `$network`: `0`, or `1` with `--network`. The value `1` gives shell commands network access.
   - `$project_mcp`: `0`, or `1` with `--project-mcp`. The value `1` makes Codex trust `$project` and load its MCP servers. Use it only for a repository that you trust. The commands of those servers run outside the sandbox.
4. For `plan <path>`, the file must be readable and nonempty. Pass its absolute path.
5. Create the run directory with `run=$(mktemp -d /tmp/delegate-codex.XXXXXX)`. Write `prompt.txt` as literal data with a quoted heredoc. Do not put the text into shell code. See [Prompt](#Prompt) for the content.
6. Write the baseline from `$project`. If a command fails or a path is not readable, stop:

```bash
snap() { # call as: when=before snap   (or when=after snap)
  ( set -o pipefail; cd "$project" || exit 1
    git status --porcelain=v1 -uall > "$run/status-$when.txt" &&
    { git rev-parse HEAD; git symbolic-ref -q HEAD; true; } > "$run/head-$when.txt" &&
    git ls-files -z --modified --others --exclude-standard | while IFS= read -r -d '' p; do
      if [ -e "$p" ] || [ -L "$p" ]; then shasum -a 256 -- "$p" || exit 1; else echo "ABSENT $p"; fi
    done > "$run/hash-$when.txt" )
}
when=before snap
```

7. Disable the user-global MCP servers. The project servers follow `--project-mcp`. A global server is a server in the list from `/tmp`:

```bash
iso=(--disable hooks --disable plugins --disable apps -c 'notify=[]')
global=$(cd /tmp && codex mcp list --json "${iso[@]}")
mcp_args=()
if [ "$(jq length <<<"$global")" -gt 0 ]; then
  map=$(jq -r '"mcp_servers={" + ([.[] | "\(.name|@json)=" +
    (if .transport.type=="stdio" then "{command=\(.transport.command|@json),enabled=false}"
     else "{url=\(.transport.url|@json),enabled=false}" end)] | join(",")) + "}"' <<<"$global")
  mcp_args=(-c "$map")
fi
trust=()
if [ "$project_mcp" = 1 ]; then
  phys=$(cd "$project" && pwd -P)
  python3 - "${CODEX_HOME:-$HOME/.codex}/config.toml" "$phys" <<'PY' || exit 1
import sys, tomllib
cfg, path = sys.argv[1], sys.argv[2]
try:
    projects = tomllib.load(open(cfg, "rb")).get("projects", {})
except FileNotFoundError:
    sys.exit(0)
if projects.get(path, {}).get("trust_level") == "untrusted":
    sys.exit(f"{path} is marked untrusted in {cfg}; --project-mcp refused")
PY
  trust=(-c "$(jq -nr --arg p "$phys" '"projects={\($p|@json)={trust_level=\"trusted\"}}"')")
fi
(cd "$project" && codex mcp list --json "${iso[@]}" "${trust[@]}" "${mcp_args[@]}") |
  jq -e --argjson g "$(jq '[.[].name]' <<<"$global")" \
    '[.[] | select(.enabled and (.name as $n | $g | index($n)))] | length == 0'
```

   Stop the run in these cases:
   - The untrusted check fails.
   - A `codex mcp list` command fails.
   - The final `jq -e` fails. This means that a global server is still enabled.

   The snippet has these reasons:
   - The untrusted check is necessary because a `-c` trust override wins over a project that the user marked `untrusted`. The check needs `python3` with `tomllib` (Python 3.11 or later). An import error or a parse error also stops the run.
   - The override is one `mcp_servers` map with quoted names. A quoted dotted `-c` key creates a server with the quotes in its name.
   - Each server keeps its transport identity (`command` or `url`), because Codex merges configuration layers.
   - Codex loads the `.codex/config.toml` of a project, with its MCP servers, only when the project is trusted.
   - Without `--project-mcp`, `trust` is empty. The project servers then follow the trust decision of the user for `$project`. An untrusted path, for example a `/tmp` copy, gets no project servers.
   - With `--project-mcp`, `trust` trusts the physical path for this run only. Codex does not save a `-c` value. The physical path of `/tmp` is `/private/tmp`. The listing then shows the project servers as enabled.
8. Write `meta.json` with `jq -n --arg ...`. Use these literal keys:
   - `argv`. It never holds prompt text.
   - `project`, `form`, `skill`, `args`, `plan`, `model`, `effort`, `sandbox`, `network`, `web` and `project_mcp`.
   - `thread_id`. It stays empty until Validate.
   - `prior_run`. Only a resume sets it.

   A partial file has a missing key or an empty `thread_id`.
9. Calculate `net=(); [ "$network" = 1 ] && net=(-c sandbox_workspace_write.network_access=true)`. Then save the shell state for the later snippets: `declare -p run project model effort web network project_mcp net iso trust mcp_args > "$run/env.sh"; declare -f snap >> "$run/env.sh"`. Start each later snippet with `. "$run/env.sh"`.

## Launch

This step is complete when `$run/pid.txt` holds the PID of the running child. The exit status goes into `$run/exit.txt`.

```bash
. "$run/env.sh"
( codex exec --ignore-rules "${iso[@]}" "${trust[@]}" "${mcp_args[@]}" \
    -c 'approval_policy="never"' -c "model_reasoning_effort=\"$effort\"" \
    -s workspace-write "${net[@]}" -c "web_search=\"$web\"" \
    -m "$model" -C "$project" --json -o "$run/last-message.md" - \
    < "$run/prompt.txt" > "$run/events.jsonl" 2> "$run/stderr.txt"
  echo $? > "$run/exit.txt" ) &
echo $! > "$run/pid.txt"
```

- The `-` argument and the redirected prompt file are necessary. Without them, Codex waits for stdin ("Reading additional input from stdin...").
- `approval_policy="never"` works with `workspace-write`. A command that needs more access fails and does not ask. Thus the run stays headless.
- If the model is not available, report the error. Do not change the model.
- If the host stops background children at the end of the call, use the background-process function of the host for the same command.

## Wait

This step is complete when `$run/exit.txt` exists, or when the child is no longer alive:

```bash
. "$run/env.sh"
until [ -f "$run/exit.txt" ] || ! kill -0 "$(cat "$run/pid.txt")" 2>/dev/null; do sleep 10; done
[ -f "$run/exit.txt" ] || echo killed > "$run/exit.txt"
```

If the host times out while the child is alive, start Wait again. Run Validate only after this loop ends. A `killed` exit makes the run incomplete.

## Validate

This step is complete when all of these are true:

- `validate.txt` holds one `PASS` or `FAIL` line for each run check.
- `delta.txt`, `diffstat.txt`, `head-after.txt` and `violations.txt` exist. An empty file means that there is nothing to report.

Run checks:

- `exit.txt` is `0`.
- `events.jsonl` is complete JSONL, and `jq -s .` can parse it. It has a `thread.started` event with a `thread_id`, and a `turn.completed` event. It has no `turn.failed` event and no error event.
- `last-message.md` is nonempty.
- For a resume only: `thread_id` is the same as the requested ID.
- `stderr.txt` does not match `grep -qiwE 'not (logged|signed) in|log in|sign in|unauthori[sz]ed'`. If it matches, report "codex is not signed in".

Write `thread_id` into `meta.json`. Then run `. "$run/env.sh"; when=after snap`, whatever the results of the checks are. Then calculate these files:

Use this snippet. The list after it gives the rules that it applies:

```bash
. "$run/env.sh"
cd "$project" || exit 1
# No positional parameters here: Claude Code replaces them with the skill args.
st() { while IFS= read -r l; do [ "${l:3}" = "$path" ] && printf '%s\n' "$l"; done < "$run/status-$side.txt"; }
hs() { while IFS= read -r l; do { [ "$l" = "ABSENT $path" ] || [ "${l:66}" = "$path" ]; } && printf '%s\n' "$l"; done < "$run/hash-$side.txt"; }
: > "$run/delta.txt"; : > "$run/violations.txt"; clean=()
{ cut -c4- "$run/status-before.txt" "$run/status-after.txt"
  sed -E 's/^(ABSENT |[0-9a-f]{64}  )//' "$run/hash-before.txt" "$run/hash-after.txt"; } | sort -u > "$run/paths.txt"
while IFS= read -r p; do
  path=$p; sb=$(side=before st); sa=$(side=after st); hb=$(side=before hs); ha=$(side=after hs)
  if [ "$sb" != "$sa" ] || [ "$hb" != "$ha" ]; then
    if [ ! -e "$p" ] && [ ! -L "$p" ] && [ "${hb#ABSENT }" = "$hb" ]; then label=removed
    elif [ -n "$sb" ]; then label="changed (already dirty)"
    elif [ "${sa:0:2}" = "??" ]; then label=new
    else label=changed; fi
    echo "$label: $p" >> "$run/delta.txt"
    [ -z "$sb" ] && [ "$label" != new ] && clean+=("$p")
  fi
  if [ "${sb:0:2}" != "??" ] && [ "${sa:0:2}" != "??" ] && [ -n "$sb$sa" ]; then
    ib=${sb:0:1}; ia=${sa:0:1}; [ "${ib:- }" = "${ia:- }" ] || echo "index changed: $p" >> "$run/violations.txt"
  fi
done < "$run/paths.txt"
cmp -s "$run/head-before.txt" "$run/head-after.txt" || echo "HEAD moved" >> "$run/violations.txt"
if [ "${#clean[@]}" -gt 0 ]; then git diff --stat -- "${clean[@]}"; fi > "$run/diffstat.txt"
```

- `delta.txt`. It lists each path whose status line or hash entry is different between `-before` and `-after`. An `ABSENT` entry counts as a hash entry. Mark each path with the first label that applies:
  1. removed: the path does not exist on disk after the run (`[ ! -e "$p" ] && [ ! -L "$p" ]`), and it existed before. It existed before if `hash-before.txt` has no `ABSENT` entry for it.
  2. changed (already dirty): the path has a line in `status-before.txt`.
  3. new: the path is `??` after the run.
  4. changed: all other paths.

  A path that was dirty before never gets the label changed or new. Git cannot separate the edits of Codex from the earlier edits.
- `diffstat.txt`. Run `git diff --stat -- <delta paths that were clean in the baseline>` from `$project`. This file does not include new files. `delta.txt` lists them.
- `violations.txt`, with one line for each violation:
  - `head-after.txt` is not the same as `head-before.txt`.
  - A path that is not `??` has a different index column than in the baseline. The index column is the first character of the status line. A path with no status line has a space in that column.

## Return

This step is complete when the response holds each part for its outcome.

If all run checks are PASS, return these parts in this order:

1. `last-message.md` verbatim, byte for byte.
2. The content of `violations.txt`, then `delta.txt` and `diffstat.txt`.
3. The run directory, `thread_id`, `$project`, model, effort, sandbox, network and web. Also give the project MCP source: `--project-mcp`, or the trust decision of the user.
4. The hint `delegate-to-codex resume <run-dir> "<message>"`.

If the run is incomplete, return these parts:

1. The run directory and the failed checks from `validate.txt`.
2. The last 30 lines of `stderr.txt`. Mask tokens and keys.
3. `violations.txt`, the delta and the diffstat.
4. The resume hint, if Validate recorded a `thread_id`.

## Prompt

Each prompt has a harness line and the git guardrail sentence of the plan form. The harness line is "You are running in Codex CLI on model `<model>` (OpenAI GPT family)." The harness line comes first, except in the `skill` form. In the `skill` form, the invocation line comes first and the harness line follows it.

- plan: the contract, then the absolute plan path, then "read and follow the project's agent instruction files". The contract is:

  > Implement the plan as written and run its verification. Ask nothing: where the plan is ambiguous or you are blocked, stop and report. Edit files in place and leave them unstaged. Hard guardrail: never run git add, commit, branch, checkout, switch, stash, reset, rebase, push or worktree. End with a report of what you did, verified, deviated from, and left open.

- skill: one line `$<name> <args>`, with the args verbatim. Then add: "Run headless. Where the skill says to ask the user, stop and report what you would have asked."
  - Codex finds skills only in `.agents/skills/` of the git root.
  - If `$project/.agents/skills/<name>/SKILL.md` does not exist, find the sibling `../<name>/SKILL.md` of this file with `realpath`. Then pass: "Read `<absolute SKILL.md>` and follow it."
  - This method works only for a skill with one file. If that folder holds other files than `SKILL.md`, stop and report. If neither path exists, stop and report.
- resume: the message verbatim.

## Resume

This step is complete when all of these are true:

- `prompt.txt` holds the harness line, the message and the guardrail.
- `meta.json` holds each key of Prepare item 8.
- The run passes [Validate](#Validate).

1. Read `<prior-run-dir>/meta.json`. If the file is missing, not readable or partial, stop the resume.
   - Take these values only from this file: project directory, form, skill name, plan path, model, effort, network, web, project MCP and thread ID. Do not take them from the current directory or from the defaults.
   - Check `$project` again as in Prepare item 2. Use `git -C "$project" rev-parse --show-toplevel` and `git -C "$project" rev-parse HEAD` on the recorded path.
   - Set `thread_id=$(jq -r .thread_id "<prior-run-dir>/meta.json")`.
2. Prepare the new run:
   - Create a new `$run` with the `mktemp` of Prepare item 5.
   - Write `prompt.txt`. See [Prompt](#Prompt).
   - Write the baseline as in Prepare item 6. This also defines `snap`.
   - Define `iso`, `trust` and `mcp_args`, and pass the MCP check, as in Prepare item 7. Build `trust` from the recorded `project_mcp`.
   - Calculate `net`. Save `env.sh` with `thread_id` added to the `declare -p` list.
   - Write a new `meta.json`. Copy each prior field, except `argv` and `prior_run`. Set these two fields for this run.
3. Run the command from `$project`. The `resume` command does not accept `-C` or `-s`, so the sandbox is a configuration value. Use the exact thread ID:

```bash
. "$run/env.sh"
( cd "$project" && codex exec resume --ignore-rules "${iso[@]}" "${trust[@]}" "${mcp_args[@]}" \
    -c 'approval_policy="never"' -c 'sandbox_mode="workspace-write"' \
    -c "model_reasoning_effort=\"$effort\"" "${net[@]}" -c "web_search=\"$web\"" \
    -m "$model" --json -o "$run/last-message.md" "$thread_id" - \
    < "$run/prompt.txt" > "$run/events.jsonl" 2> "$run/stderr.txt"
  echo $? > "$run/exit.txt" ) &
echo $! > "$run/pid.txt"
```

Then do Wait, Validate and Return as above.
