# Quick start

To have an agent do this for you, use the prompt in the [README](../README.md#let-your-agent-set-it-up).

## Install

```bash
git clone https://github.com/Jake-MiM/kawashima
pipx install ./kawashima        # or pip, inside a virtual environment
kawashima init ~/my-vault
```

The vault is its own git repo, separate from this one. **Keep its remote private.** It
will contain details about your life and infrastructure.

## 1. Define your entities

Edit `~/my-vault/entities.md`, then re-run
`kawashima init ~/my-vault` to generate a hub page for each.

## 2. Load transcripts

Request a data export in Claude's privacy settings and put its
`conversations.json` in `~/my-vault/conversations/`.

## 3. Calibrate the extraction prompt

Output quality depends on this step more than any
other.

```bash
export ANTHROPIC_API_KEY=...
export KAWASHIMA_VAULT=~/my-vault
kawashima extract --dry-run --limit 20
```

Read every proposed note. To tune the behaviour, copy
[`prompts/extract.md`](../src/kawashima/prompts/extract.md) to `~/my-vault/prompts/`, which
overrides the built-in system prompt. Then run it for real:

```bash
kawashima extract
```

## 4. Connect your agents

- **Claude Code:** import the vault's rules in `~/.claude/CLAUDE.md`:

  ```
  @~/my-vault/AGENTS.md
  ```

- **Codex and other harnesses:** add this to the global instructions file, such as
  `~/.codex/AGENTS.md`:

  ```
  My systems and projects are documented in ~/my-vault. Before answering anything
  about them, read ~/my-vault/AGENTS.md, then search ~/my-vault/notes.
  ```

- **Claude desktop app:** expose the vault through a filesystem MCP server and reference
  it in your preferences.

## Note schema

```markdown
---
id: 2026-04-22-payment-webhooks-arrive-twice
type: fix
entities: ["[[bakery-site]]", "[[payments]]"]
confidence: high
superseded_by: null
...
---
The payment provider sometimes delivers the same webhook twice, which created
duplicate orders.

Fix: store the event id in a table with a UNIQUE constraint and ignore repeats.
```

See the [example vault](../examples/vault) for a full set.

Next: [run it on a schedule](automation.md) and [install the skills](skills.md).
