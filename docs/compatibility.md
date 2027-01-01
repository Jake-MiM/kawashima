# Compatibility and limitations

Retrieval is harness-agnostic. Ingestion and the LLM pipeline are Claude-only for now.

| Component | Support |
|---|---|
| Retrieval | Any agent harness with file access |
| Pre-commit guardrails | Model-independent |
| Agent skills | Standard `SKILL.md` format. Not yet tested outside Claude Code |
| Transcript ingestion | Claude.ai exports and Claude Code sessions |
| `extract` and `maintain` | Anthropic API |

**Running agents through a control plane?** Apps that orchestrate several coding agents
behind one interface drive the harnesses you already have installed. kawashima integrates
at the harness level, so what matters is the harness you select inside it. Automatic
capture relies on Claude Code's hooks and hasn't been tested through a control plane. In
other harnesses, use `/session-memory` instead.

## Limitations

- Transcripts are sent to the Anthropic API for inference.
- Scheduled jobs check notes against each other, not against ground truth. Detecting drift
  takes `/reality-test`, which you run yourself.
- In a large vault, two duplicates can land in different batches and be missed.
- Conversations under 5 turns are skipped, and very long ones are sampled.
- Developed and tested on Linux. macOS and Windows are untested.
