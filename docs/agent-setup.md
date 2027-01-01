# Agent setup runbook

Instructions for a coding agent installing kawashima on its user's machine. Humans can
follow it too, but the [quick start](quick-start.md) is shorter.

## Ground rules

- **Never ask for the API key, and never read, print or accept it in chat.** The user
  enters it themselves in step 3. If they paste one anyway, don't use it, and tell them to
  revoke it.
- **Ask before anything that costs money, edits an existing file, or pushes to a remote.**
  Show the change first.
- Don't overwrite. If something already exists, say so and work with it.
- Do one step at a time and check it worked before the next. If a check fails, stop and
  explain. Don't work around it.

## 1. Check the requirements

Check for `git`, Python 3.10 or newer, and `gitleaks`. Report what's missing and offer to
install it with the platform's package manager. This project is tested on Linux only, so
tell macOS and Windows users that.

Then ask the user, in one message:

1. Where should the vault go? Default: `~/my-vault`. It must not be inside another git repo.
2. Which systems, projects, tools and subjects do they talk to AI about most? Aim for 10
   to 20. These become the entities.
3. Which source will they use: a Claude.ai data export, Claude Code sessions, or both?

## 2. Install

Clone the repo if you haven't, then install into an isolated environment. Many systems
refuse a plain `pip install`.

```bash
pipx install ./kawashima
```

Without pipx:

```bash
python3 -m venv ~/.local/share/kawashima
~/.local/share/kawashima/bin/pip install ./kawashima
```

With a venv, use the full path to its `bin/kawashima` everywhere below. Check with
`kawashima --version`, then create the vault:

```bash
kawashima init <vault>
```

Replace the example entities in `<vault>/entities.md` with the user's answers, keeping the
format exactly: a lowercase, hyphenated name in backticks, an em dash, one line of
description. Leave the `AUTO-ADDED` marker in place. Show the list, adjust it, then run
`kawashima init <vault>` again to create the hub pages.

Make the first commit in the vault. This also proves the pre-commit guardrails work.

## 3. API key

Point the user to <https://console.anthropic.com> to create a key. On Claude Max, Ultra or
Team, mention that [monthly API credits](https://support.claude.com/en/articles/17154008)
may cover the cost once claimed.

Ask them to run this **themselves, in their own terminal**. It saves the key to a file only
they can read, without showing it on screen:

```bash
(umask 077; printf 'API key: '; read -rs k; printf 'export ANTHROPIC_API_KEY=%s\n' "$k" > ~/.kawashima_key)
```

If `~/.kawashima_key` already exists, ask before replacing it. Afterwards, confirm the file
exists and isn't empty. Don't open it. Load it in the same command as each job:
`. ~/.kawashima_key && kawashima ...`

## 4. Load transcripts

- **Claude.ai:** the user requests a data export in Claude's privacy settings and downloads
  it from the emailed link. Put `conversations.json` in `<vault>/conversations/`.
- **Claude Code:** add a `SessionEnd` hook to `~/.claude/settings.json`, as shown in
  [automation.md](automation.md). Merge it with any hooks already there and show the diff first. It only captures
  sessions from now on.

If there's nothing to load yet, skip to step 6 and tell the user to come back.

## 5. Calibrate, then run

Both commands call the API and cost money. Say so and get a yes before each.

```bash
. ~/.kawashima_key && kawashima --vault <vault> extract --dry-run --limit 20
```

It usually finishes within an hour, as it waits for a batch. Go through the proposed notes
with the user. If they're too trivial or miss things, copy the built-in `prompts/extract.md`
to `<vault>/prompts/extract.md`, adjust it there and repeat.

When they're happy, explain that the full run covers their whole history and costs more,
then run it without `--dry-run` and `--limit`.

## 6. Connect the agents

Ask which tools they use, then follow "Connect your agents" in [quick-start.md](quick-start.md) for each one.
Offer to install the three skills from `skills/`. Show each change to an existing file
before making it.

Offer to schedule `extract` weekly and `maintain` monthly if the machine suits it. Use full
paths. Options are in [automation.md](automation.md).

## 7. Finish

Run `kawashima --vault <vault> validate`, then summarise: where the vault is, how many
notes it has, what's connected, what's scheduled, and anything skipped.

If they want an off-machine copy, the remote **must be private**. Check its visibility
before the first push.
