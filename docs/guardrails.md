# Pre-commit guardrails

`kawashima init` installs a git pre-commit hook in the vault. Both gates are
deterministic and run locally, with no model calls and no network access. If either
fails, the commit is refused.

| Gate | Implementation | Rejects |
|---|---|---|
| **Schema validation** | Built in | Missing or invalid frontmatter, undefined entities, bodies over 15 lines, ids that don't match the filename |
| **Secret scan** | [gitleaks](https://github.com/gitleaks/gitleaks), an external dependency | Anything matching a known credential pattern, such as API keys and tokens |

The hook fails closed: without gitleaks, commits are refused rather than going through
unscanned. Opt out with `init --no-secret-scan`.

Known limits:

- gitleaks is pattern-based. It's reliable on API keys but can miss a plain password
  written in a sentence. The extraction prompt also instructs the model never to record
  secrets.
- It doesn't detect PII such as names or addresses, hence the private remote.
- `git commit --no-verify` bypasses both gates. They protect against accidents, not
  intent.

If you already have a pre-commit hook, `init` leaves it alone. Add this line to it, plus a
gitleaks call if you want the scan:

```bash
KAWASHIMA_VAULT="$(git rev-parse --show-toplevel)" kawashima validate --staged || exit 1
```
