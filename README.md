# devkit v3

A small personal plugin on top of [superpowers](https://github.com/obra/superpowers) for
Claude Code and GitHub Copilot CLI. superpowers gives the method (brainstorm, plan,
execute, review). devkit adds only:

- size routing at session start (small changes skip brainstorming and subagents);
- a store outside the repository (`~/.devkit/projects/<host>/<owner>/<repo>/`) for specs,
  plans, backlog and project rules;
- model and concurrency rules for subagents;
- a Jev hook that reads each prompt together with the agent's last message and
  sorts it: a **correction** of the agent becomes a record that the `learn` skill turns into
  a rule; **design feedback** (disagreeing in a brainstorm) is not recorded; an **issue**
  (a bug you report) goes to the project's backlog inbox; pasted text is not judged. The
  hook tells the agent in the same turn, in Claude Code and in Copilot CLI;
- the skills `ask-codex` and `backlog`;
- [Rex](https://www.superlogical.com/rex/docs) support: in a Rex terminal, `ask-codex`
  and CI watches run in a split pane below the agent (a tab if a split is already open),
  marked working, then done or failed, in the Rex tab bar; dev servers run in a `server` tab
  and are ready when Rex sees their port. The agent waits without polling and closes its
  panes when done (a failed one stays open). Screenshots open with `rex open`. Subagents stay in the session. Rex's own skill
  and hook (`rex skill setup`) give the commands and, in Claude Code, the pane; devkit adds
  the pane in Copilot CLI, where Rex has no hook. Without Rex nothing changes.

Supported: Claude Code and Copilot CLI (terminal) only. No VS Code, Kiro or OpenCode.

## 1. Requirements

| What | Why | Install (macOS) |
|---|---|---|
| `git` | store key, worktrees | `brew install git` |
| `python3` 3.9 or later | the two hooks (standard library only) | macOS has it; or `brew install python` |
| Claude Code | harness | `brew install --cask claude-code` |
| Copilot CLI (optional) | harness; needs a Copilot subscription | `brew install --cask copilot-cli`, then run `copilot` and type `/login` |
| Codex CLI (optional) | only for the `ask-codex` skill | `brew install --cask codex` or `npm install -g @openai/codex` |
| Rex (optional) | tabs for Codex, servers and CI | install Rex, then `rex skill setup` |
| TypeSafe API key (optional) | only for the Jev hook | see [Jev key](#4-jev-key) |

Without Codex or a Jev key, everything else works; those two parts do nothing.

## 2. Install in Claude Code

Install in the **user** scope, so that devkit works in every project:

```bash
claude plugin marketplace add andmev/devkit
claude plugin install devkit@devkit --scope user
```

Claude Code installs `superpowers` by itself (it is a declared dependency). Check:

```bash
claude plugin list    # devkit@devkit and superpowers@... both "enabled", scope user
```

Start a **new** session after the install. A resumed session keeps its old context; on a
resume or fork, devkit adds only the `learn` reminder.

## 3. Install in Copilot CLI

Copilot CLI has no plugin dependencies, so install superpowers first:

```bash
copilot plugin marketplace add obra/superpowers-marketplace
copilot plugin install superpowers@superpowers-marketplace
copilot plugin marketplace add andmev/devkit
copilot plugin install devkit@devkit
copilot plugin list   # superpowers and devkit
```

Copilot CLI does not read `~/.claude/CLAUDE.md`. The devkit session hook adds it to every
Copilot session (cut at 40,000 characters), so one file holds your global rules for both.

## 4. Jev key

The Jev hook sends each prompt (secrets and e-mail addresses removed) to TypeSafe Jev and
records it only when you are unhappy with the agent. It runs in every project. Put the key
in the macOS Keychain:

```bash
security add-generic-password -s typesafe-api-key -a "$USER" -w
```

Or set `TYPESAFE_API_KEY`, or `TYPESAFE_API_KEY_FILE` (a file with only the key; the only
way on Linux and Windows, which have no Keychain). Without a key, the hook sends nothing,
and each session start says that Jev is off on this machine. It also says so when Jev
failed on the last 3 prompts.

## 5. Check that it works

In a git repository, start a new session and ask:

> Quote exactly the line from your context that starts with 'devkit store:'.

The answer must be a path like `~/.devkit/projects/github.com/<owner>/<repo>`. In a folder
without git there is no store, and the agent gets only the routing text.

## Where things are on disk

| Path | What |
|---|---|
| `~/.devkit/projects/<host>/<owner>/<repo>/` | project store (made by the session hook) |
| `.../specs/`, `.../plans/` | superpowers specs and plans (not in the repository) |
| `.../backlog/` | `backlog` skill: one file per item |
| `.../backlog/inbox.jsonl` | problems you reported, written by Jev, sorted by `backlog` |
| `.../runs/` | `ask-codex` output and other run logs |
| `.../rules.md` | project rules; the session hook shows them to the agent |
| `~/.claude/feedback/unhappy.jsonl` | Jev records |
| `~/.claude/feedback/handled.jsonl` | records that `learn` handled |
| `~/.claude/feedback/jev-status.json` | result of the last Jev call (ok, no key, error) |
| `~/.claude/CLAUDE.md` | global rules (`learn` adds lines here); Copilot gets it from the hook |
| `~/.claude/projects/<main checkout slug>/memory/` | memory notes that `learn` writes for mild records |

A repository without an `origin` remote gets the key `local/<folder>-<root commit>`. A
worktree uses the store of its main checkout. devkit never writes files into a project
repository.

## Update

```bash
claude plugin marketplace update devkit && claude plugin update devkit@devkit
copilot plugin marketplace update && copilot plugin update devkit@devkit
```

Then start a new session.

## Uninstall

```bash
claude plugin uninstall devkit@devkit --scope user
claude plugin prune                  # removes superpowers if nothing else needs it
claude plugin marketplace remove devkit
copilot plugin uninstall devkit@devkit
copilot plugin marketplace remove devkit
```

The store (`~/.devkit/`) and `~/.claude/feedback/` stay. Delete them by hand if you want.

## Coming from devkit v2

v2 had other parts (setup, plan, exec, Kiro, OpenCode). Remove them before you install v3:

- Claude Code: `claude plugin uninstall devkit@devkit` and `devkit-cloudflare@devkit` in every
  scope where they are (`claude plugin list`), then `claude plugin marketplace remove devkit`.
- OpenCode: remove `~/.config/opencode/devkit/`, `~/.config/opencode/plugins/devkit/`,
  `~/.config/opencode/agents/devkit-*.md`, `~/.config/opencode/skills/devkit-*`.
- Kiro CLI: remove the devkit files that `install-manifest.json` in the Kiro home lists.
- The store stays valid: v3 uses the same keys. Old v2 rules in `<store>/rules.md` now reach
  every session; remove the ones that name v2 tools (`tools/build.py`, `rules.py`, Kiro).

## Develop

```bash
python3 -m unittest discover -s tests -t . -v < /dev/null
```

Rules for agents that change this repository: [CLAUDE.md](CLAUDE.md).
