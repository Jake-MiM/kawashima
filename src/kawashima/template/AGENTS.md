# Persistent memory vault

Long-term memory for AI agents: durable facts about the owner's systems, projects and
domain that a model won't have in its weights or context window. Retrieve from it before
answering anything that touches the entities in `entities.md`, rather than guessing or
asking to be re-briefed.

## Retrieval

1. Check `entities.md` for the entities covered.
2. Search `notes/` by entity or tag.
3. Read the matching notes. They are short; 3 to 5 is normal.
4. Ignore any note whose `superseded_by` is not null. Read the note it points to.
5. Treat `confidence: medium` as provisional, and say so if you rely on it.

Do not load the whole vault into context. It is built for targeted retrieval.

## Layout

```
notes/          one fact per file
entities.md     controlled vocabulary: the only valid link targets
entities/       one hub page per entity, for backlinks and graph view
conversations/  raw transcripts awaiting extraction (ignore)
```

## Note schema

```yaml
---
id: 2026-03-14-backup-runs-before-updates     # date + slug, same as the filename
type: decision                                # fix | fact | decision | reference
entities: ["[[home-server]]", "[[backups]]"]  # must exist in entities.md
tags: [cron]                                  # free-form, lowercase
created: 2026-03-14
updated: 2026-03-14
source: claude-chat                           # claude-code | claude-chat | manual (anything else)
confidence: high                              # high | medium
superseded_by: null                           # note id, "retired", or null
---
```

Body: 15 lines or fewer. State the fact, fix or decision, with exact commands,
paths and versions. No narrative and no account of how it was found.

- **fix**: something broke and this resolved it. Symptom, then fix.
- **fact**: a stable truth about the setup or domain.
- **decision**: a choice and its reason, so it isn't argued again.
- **reference**: a procedure or lookup worth keeping.

## Writing notes

You may write a note directly when a session produces a fact that would still
matter in six months. Follow the format, use existing entities and commit it.
The pre-commit hook refuses malformed notes.

Never record a password, key or token, even partly. Note where it lives instead.
Preferences, moods and work in progress don't belong here.
