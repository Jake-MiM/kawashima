---
id: 2026-04-22-payment-webhooks-arrive-twice
type: fix
entities:
- '[[bakery-site]]'
- '[[payments]]'
tags:
- webhooks
created: '2026-04-22'
updated: '2026-04-22'
source: claude-code
confidence: high
superseded_by: null
---

The payment provider sometimes delivers the same webhook twice, which created duplicate orders.

Fix: store the event id in a table with a UNIQUE constraint and ignore repeats.
