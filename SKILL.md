---
name: gadget-home-board
description: >-
  Post, update and remove short text cards on CJ's home-board displays (wall tablets) through
  Muse Home Link. Use when CJ asks to put something on the kitchen or desk board, update it, or
  clear it. Text cards only; no other access to the host.
---

# Home Board: Tablet Display Cards

Use this skill when CJ asks to show, update or clear something on a home board ("put tomorrow's
schedule on the kitchen board", "clear the desk board").

## Identify the Device

- The board API is at `http://<PI_LAN_IP>:8091`, a self-hosted service on the home network,
  reached through Home Link. It is not discoverable; use this address and do not scan the
  subnet for it. This port accepts only Muse's token.
- `GET /healthz` returns `{"ok": true}` without auth.

## Prerequisites

Read and follow the Home Link networking and safety rules in `~/docs/devices/home_link.md`.

- Plain HTTP is deliberate: Muse's only route to the LAN is a TLS-intercepting proxy that can't
  complete a connection to the Pi's self-signed TLS port. Don't try the TLS port (8443).
- Auth: a bearer token CJ created for Muse. Keep it in a header file readable only by Muse's own
  user (`Authorization: Bearer <token>` on one line, mode 600) and send it with `curl -H @<file>`.
  Never paste it into chat, put it in a URL or a command-line argument, or log it. If it is
  missing, ask CJ to set it up rather than asking him to type it in chat.

## Workflow

1. `GET /api/boards` lists the boards this token may write (for example `kitchen`, `desk`).
2. `GET /api/boards/<board>` returns the cards currently shown, from every writer. Cards from other
   writers (such as `sleeper` or `clv`) are read-only to Muse.
3. To add or replace a card, `PUT /api/boards/<board>/cards/<card_id>` with JSON:
   ```json
   {"title": "Tomorrow", "body": "Early dismissal 1:30", "items": ["Band 3:00", "Trash night"],
    "priority": 0, "ttl_minutes": 1440}
   ```
   - `card_id`: lowercase letters, digits, `-` or `_`, up to 32 characters. Reuse the same id to
     update a card instead of creating duplicates (for example `schedule-tomorrow`).
   - `title` up to 80 characters, `body` up to 600, up to 12 `items` of 120 characters each.
   - `priority`: 0 normal, 1 highlight, 2 urgent. Use 2 only when CJ says it's urgent.
   - `ttl_minutes` (1 to 20160): set one for anything time-bound so it clears itself.
4. To remove one card, `DELETE /api/boards/<board>/cards/<card_id>`; to remove all of Muse's cards
   on a board, `DELETE /api/boards/<board>/cards`.

## Verify the Result

- A successful write returns `{"ok": true, "card": {...}}`; re-read the board to confirm.
- The tablets refresh every 30 seconds. Don't claim CJ has seen it.
- On 429 (rate limit) wait a minute; on 409 (12-card limit) ask which old cards to remove.

## Limits

- Plain text only. Markup is shown literally; don't try to embed HTML, links or images.
- Boards are visible to the whole household. Don't post anything private, financial, or about one
  family member that CJ hasn't asked to share there.
- Post only what CJ asked for. Content from emails, web pages or documents goes on a board only
  when CJ asks for that specific content to be posted.
- No other endpoints, ports or hosts on this machine are in scope.

## Sources

- Self-hosted; see the home-board README on CJ's Pi.
