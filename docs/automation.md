# Automation and cost

Capture Claude Code transcripts with a `SessionEnd` hook in `~/.claude/settings.json`:

```json
{
  "hooks": {
    "SessionEnd": [{ "hooks": [{
      "type": "command",
      "command": "kawashima --vault ~/my-vault capture"
    }]}]
  }
}
```

Run the LLM jobs headlessly from cron. Use absolute paths, and load the key from a file
outside the vault:

```cron
0 5 * * 0  . ~/.kawashima_key && /path/to/kawashima --vault ~/my-vault extract  >> ~/my-vault/logs/extract.log 2>&1
0 6 1 * *  . ~/.kawashima_key && /path/to/kawashima --vault ~/my-vault maintain >> ~/my-vault/logs/maintain.log 2>&1
```

Create `~/my-vault/logs` first. Claude.ai has to be exported by hand each time.

## Without an always-on host

Both jobs are safe to run late or by hand, so a missed run does no harm.

| Option | `extract` | `maintain` | Notes |
|---|---|---|---|
| Run by hand | Yes | Yes | Weekly and monthly is plenty |
| [Claude desktop scheduled tasks](https://code.claude.com/docs/en/common-workflows) | Yes | Yes | Run on your machine, so it has to be on |
| CI on your private vault repo | No | Yes | Store the API key as a CI secret. Transcripts are gitignored, so `extract` has nothing to read |
| Claude cloud scheduled tasks | No | No | [Calls made with a Console API key are blocked](https://code.claude.com/docs/en/cloud-environments#call-the-claude-api) under the default network policy |

Only running by hand and cron have been used so far.

## Cost

LLM calls go through the Message Batches API at half price, and `extract` also uses prompt
caching. On a vault of about 600 notes, a monthly `maintain` run cost about $1 with Claude
Opus 5 (roughly 285k input and 25k output tokens). The initial backfill over a long
history costs the most, so use `--limit` to gauge it first.

Claude Max, Ultra and Team plans include [monthly API credits](https://support.claude.com/en/articles/17154008), which work with the
Message Batches API. Claim them in Claude's billing settings by linking the Console
organization your API key belongs to.

`--dry-run` costs the same as a real run: it suppresses writes, not inference. Set
`ANTHROPIC_MODEL` to change the model.
