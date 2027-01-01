---
id: 2026-02-11-photo-thumbnails-blank-after-upgrade
type: fix
entities:
- '[[photo-library]]'
- '[[docker]]'
tags:
- upgrade
created: '2026-02-11'
updated: '2026-02-11'
source: claude-chat
confidence: high
superseded_by: null
---

After upgrading the photo library, every thumbnail was blank.

Cause: the machine-learning container was still on the old image tag.

Fix: pin both containers to the same version in compose.yml, then
  docker compose pull && docker compose up -d
