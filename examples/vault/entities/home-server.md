# home-server

small Linux box under the stairs. Runs everything in containers.

```dataview
TABLE WITHOUT ID file.link AS note, type, created
FROM "notes"
WHERE contains(entities, this.file.link) AND superseded_by = null
SORT created DESC
```
