<p align="center">
  <img src="docs/banner.png" alt="brain" width="387">
</p>

# kawashima

**A persistent memory layer for AI agents, distilled from your Claude conversations.**

LLM agents are stateless. Every session starts with an empty context window, so you
re-brief the model on the same systems, decisions and fixes. kawashima runs an LLM
pipeline over your past transcripts, extracts the durable facts, and stores each one as
an atomic markdown note. Any agent harness that can read files retrieves them on demand.

Harness-agnostic on the read side. Plain markdown in git, so it's greppable, diffable and
revertible. No vector database, no embeddings, no server.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/how-it-works-dark.svg">
  <img alt="Architecture: Claude.ai exports and Claude Code transcripts land in conversations. The extract job distils them into notes weekly, and the maintain job consolidates notes monthly. Every commit passes schema validation and a gitleaks secret scan. Agent harnesses retrieve from notes. Three agent skills connect notes to the session context, the live environment and installed skills." src="docs/how-it-works-light.svg">
</picture>

## Let your agent set it up

Paste this into Claude Code, or any coding agent that can run commands on your machine:

```text
Set up kawashima for me: https://github.com/Jake-MiM/kawashima

Clone the repo, read docs/agent-setup.md and follow it step by step. Ask me what you
need to know, and check with me before spending money, editing any of my existing files
or pushing anything. Never ask me to paste my API key into this chat.
```

It checks the requirements, creates your vault, helps you choose entities, calibrates the
first extraction and connects your agents. You can read [the runbook](docs/agent-setup.md)
it follows first. To do it yourself, see [Quick start](docs/quick-start.md).

## Requirements

- [ ] **Python 3.10+** and **git**
- [ ] **[Anthropic API key](https://console.anthropic.com)** with a few dollars of credit. Your transcripts are sent to this API. **On Claude Max, Ultra or Team?** Your plan includes [monthly API credits](https://support.claude.com/en/articles/17154008) that cover this, once you've claimed them. Free, Pro and Enterprise plans don't, so API usage is billed separately
- [ ] **[gitleaks](https://github.com/gitleaks/gitleaks#installing)** for pre-commit secret scanning
- [ ] **Source transcripts**: a Claude.ai data export, Claude Code sessions, or both
- [ ] **A private remote**, if you push the vault anywhere

Optional:

- [ ] **Claude Code**, for automatic transcript capture through its `SessionEnd` hook
- [ ] **An always-on host**, for the scheduled extract and maintain jobs. There are [alternatives](docs/automation.md#without-an-always-on-host)
- [ ] **[Obsidian](https://obsidian.md)** with Dataview, for browsing, backlinks and graph view

## Features

- **LLM extraction pipeline.** Distils raw transcripts into typed notes (`fix`, `fact`,
  `decision`, `reference`) with provenance and confidence metadata.
- **Deterministic guardrails.** The model proposes structured edits and never writes
  files. Every edit is validated first, and rejected ones are reported in the commit
  message: `[NOT APPLIED: 1 edit(s) skipped...]`.
- **Controlled vocabulary.** Notes can only link to entities you've defined, which
  prevents entity sprawl (`postgres`, `postgresql`, `pg`).
- **Supersession, not deletion.** Stale notes point to their replacement, so agents follow
  the chain to current state and history is kept.
- **Relatedness-aware batching.** Large vaults are partitioned by IDF-weighted cosine
  similarity, so likely duplicates share a context window.
- **Agentic retrieval.** Agents search the vault with grep and load only the notes they
  need, which keeps context usage low. There's no RAG index to keep in sync.
- **Secret scanning that fails closed.** No scanner, no commit.
- **Human-in-the-loop skills** for capture, drift detection and skill improvement.

## Documentation

| | |
|---|---|
| **[Quick start](docs/quick-start.md)** | Install, load transcripts, calibrate, connect your agents |
| **[Automation and cost](docs/automation.md)** | Hooks, cron, scheduling without a server, API spend |
| **[Agent skills](docs/skills.md)** | `/session-memory`, `/reality-test` and `/skill-training` |
| **[Guardrails](docs/guardrails.md)** | Schema validation, secret scanning and their limits |
| **[Compatibility and limitations](docs/compatibility.md)** | Supported harnesses, control planes, known gaps |
| **[Architecture](docs/design.md)** | Design decisions, failure modes, batching benchmark |
| **[Example vault](examples/vault)** | What the output looks like |

## Credits

Named after Dr Kawashima. He trained your brain. This trains your agent's.

Designed and run by me, and built largely with Claude. [MIT licence](LICENSE), except
`docs/banner.png`, which uses other people's artwork.
