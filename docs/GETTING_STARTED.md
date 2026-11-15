# Getting started with RepoMedic

This guide takes you from a fresh clone to your first proven bug in about 15 minutes.
It was built and tested on Windows 11. The commands are the same on macOS and Linux.
**On a Mac, read [macOS notes](#macos-notes) first.**

## 1. What you need

| Tool | Why | Get it |
|---|---|---|
| **Git** | to clone the repo | https://git-scm.com/downloads |
| **uv** | installs Python 3.12 and all dependencies for you (you don't need Python installed) | https://docs.astral.sh/uv/getting-started/installation/ |
| **Claude Code**, signed in with a **claude.ai Pro or Max subscription** | RepoMedic's AI. It runs `claude -p` on your subscription | https://docs.claude.com/en/docs/claude-code/setup |
| **Docker Desktop**, *running* | the sandbox that proves bugs by running them (optional, but without it nothing is proven) | https://www.docker.com/products/docker-desktop/ |

> **Billing note:** RepoMedic deliberately refuses to run on an Anthropic API key. It only works
> with a claude.ai subscription login, so a scan never creates a pay-per-use bill. Scans do count
> toward your subscription's usage limits. If you hit one, the scan pauses and can be resumed later.

Sign in to Claude Code once before using RepoMedic:

```bash
claude          # follow the login prompt and choose your claude.ai account; then exit
```

If `claude` isn't on your PATH (for example, you only use the VS Code extension), RepoMedic looks for
the extension's bundled binary automatically. You can also point it at a binary yourself:
`REPOMEDIC_CLAUDE_BIN=/path/to/claude` (PowerShell: `$env:REPOMEDIC_CLAUDE_BIN = "C:\path\to\claude.exe"`).

## 2. Install

```bash
git clone https://github.com/eshxxnn/repomedic.git
cd repomedic
uv sync                 # creates .venv with Python 3.12 + dependencies
```

## 3. Check your setup

Start Docker Desktop first, then:

```bash
uv run repomedic doctor --docker-probe
```

The first run builds the sandbox image, which takes a few minutes and needs internet only for that
build. It then proves the sandbox is isolated: no network, read-only, non-root. You want every line
to say `ok` and the last line to say `Healthy.`

Optional: confirm the AI round-trip works with one tiny call (no code is sent):

```bash
uv run repomedic doctor --smoke
```

## 4. Your first scan

Run the included demo. It has a planted off-by-one bug (`score > 50` should be `>= 50`):

```bash
uv run repomedic scan fixtures/dev --verify
```

You should see a finding in `grades.py` marked **reproduced**, which the dashboard shows as
**Proven**.

Then open the dashboard to explore it:

```bash
uv run repomedic dashboard        # opens http://localhost:8501
```

Pick the run, click a square in the map, and read the finding: what goes wrong, the smallest example
that triggers it, where it is, how to fix it, and the evidence from the sandbox.

## 5. Scan your own code

From the dashboard, paste a local folder path or a GitHub URL into the form and press **Start Scan**.
From the command line:

```bash
uv run repomedic scan C:\path\to\your\repo --verify
uv run repomedic scan https://github.com/owner/repo --verify --max-units 20
```

| Option | Meaning |
|---|---|
| `--verify` | try to prove each finding in the Docker sandbox (recommended) |
| `--max-units N` | only check the first N functions; good for a quick first look at a large repo |
| `--include-tests` | also scan test files (skipped by default) |
| `--model sonnet\|opus` | which Claude model inspects the code (default: `sonnet`) |
| `--no-install-deps` | don't build a cached image with the project's dependencies |
| `--resume <run_id>` | continue a paused run (usage limit, interruption) without redoing work |

> **Only scan code you're allowed to send to Claude.** RepoMedic sends one function at a time, with
> a little surrounding context, to Claude Code. Files that look like secrets are skipped and never
> sent.

Results are stored in `runs/<run_id>/` (ignored by git). See [ARCHITECTURE.md](ARCHITECTURE.md) for
what each file means.

## 6. Reading the results

| Label | Meaning |
|---|---|
| **Proven** | RepoMedic ran the code in the sandbox and it misbehaved exactly as predicted, while a control input behaved correctly |
| **Proven\*** | Proven, but "correct" was inferred from the function's name and confirmed by an independent check (provisional rule) |
| **Not yet proven** | a credible, specific issue that couldn't be demonstrated by running it; the reason is shown |
| **Disproven** | the code was run and behaved correctly, so the claim was wrong |
| **X / U** in the map | a function that couldn't be inspected (reason shown) / not checked yet (paused run) |

## 7. Troubleshooting

| Symptom | Fix |
|---|---|
| `claude auth` FAIL in `doctor` | run `claude` and sign in with a claude.ai subscription; remove any `ANTHROPIC_API_KEY` login |
| `claude binary` not found | install Claude Code, or set `REPOMEDIC_CLAUDE_BIN` (see section 1) |
| `docker daemon` FAIL, or every finding is "sandbox unavailable" | start Docker Desktop, wait until it says *running*, re-run `doctor --docker-probe` |
| `sandbox image missing` | `uv run repomedic doctor --docker-probe` |
| scan stopped with "usage limit" | wait for the reset time shown, then `uv run repomedic scan --resume <run_id>` or press **Resume** in the dashboard |
| "changed since this run started" on resume | the code changed; start a new scan instead |
| first verified scan of a project is slow | it is building a cached image of that project's dependencies; later scans reuse it |
| dashboard port already in use | `uv run repomedic dashboard --port 8502` |

## macOS notes

RepoMedic has no Windows-only code, but it hasn't been run on a Mac yet. Please report anything that breaks.

**Install the prerequisites** (with [Homebrew](https://brew.sh)):

```bash
xcode-select --install          # provides git, if you don't have it yet
brew install uv
brew install --cask docker      # Docker Desktop; open it once from Applications and let it finish starting
```

Install Claude Code from https://docs.claude.com/en/docs/claude-code/setup, then run `claude` once and sign in.

**Then follow sections 2–5 unchanged.** Use macOS paths when scanning, e.g.
`uv run repomedic scan ~/code/my-project --verify`.

**Things to know:**
- **Apple Silicon (M1–M4):** sandbox images are pulled for ARM automatically. If one isn't available
  for ARM, findings in that language show *"could not build the sandbox environment"*. Python, Node,
  Go, Rust, Java, C and Ruby images all support ARM.
- **Docker file sharing:** RepoMedic shares the scanned repo and temporary folders (under
  `/var/folders`) with containers. Both are shared by Docker Desktop's default settings. If you
  changed *Settings → Resources → File sharing*, make sure your code folder and `/var/folders` are
  listed.
- **Docker resources:** the defaults are fine. Each sandbox is capped at its own memory/CPU limits.
- **`claude` not found** after installing: open a new terminal (or check `which claude`), or set
  `export REPOMEDIC_CLAUDE_BIN=/path/to/claude`.

## 8. Run the tests

```bash
uv run pytest -q
```

No AI calls are made, and tests that need Docker are skipped automatically when it isn't running.
