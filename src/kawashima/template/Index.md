# Vault

Live views, using the Dataview plugin for Obsidian. Edit freely.

## Recent

```dataview
TABLE WITHOUT ID file.link AS note, type, entities, created
FROM "notes"
WHERE superseded_by = null
SORT created DESC
LIMIT 20
```

## Decisions

```dataview
TABLE WITHOUT ID file.link AS note, entities, created
FROM "notes"
WHERE type = "decision" AND superseded_by = null
SORT created DESC
```

## Worth checking

```dataview
TABLE WITHOUT ID file.link AS note, type, created
FROM "notes"
WHERE confidence = "medium" AND superseded_by = null
SORT created DESC
```
