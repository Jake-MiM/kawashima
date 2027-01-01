---
id: 2026-05-09-backups-moved-to-0430
type: decision
entities:
- '[[backups]]'
- '[[home-server]]'
tags:
- cron
created: '2026-05-09'
updated: '2026-05-09'
source: claude-code
confidence: high
superseded_by: null
---

Backups run at 04:30, moved from 02:00. The photo library's own database job runs at 02:00, and backing up mid-write gave unusable copies twice.

Keeps 7 daily and 4 weekly copies.
