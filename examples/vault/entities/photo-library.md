# photo-library

self-hosted photo gallery and its database.

```dataview
TABLE WITHOUT ID file.link AS note, type, created
FROM "notes"
WHERE contains(entities, this.file.link) AND superseded_by = null
SORT created DESC
```
