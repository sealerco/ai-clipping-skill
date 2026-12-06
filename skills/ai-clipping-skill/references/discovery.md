# Discovery: new VODs from the creators you clip

`discover.py` watches a list of creators, finds their new
Twitch past broadcasts and YouTube videos, and queues them. A ready VOD is taken into a campaign
folder, where the usual pipeline (transcribe, cut, check, plan, post) runs on it as the campaign's
footage. Nobody is polled without a valid grant: a `permission` block in the creators file, or a
grant in `permissions.json` under the same id (`references/permissions.md`), credit-only included.

## The creators file

`~/.ai-clipping/creators.json` (next to the ledger; `--creators` names another file). Keep each
permission's proof next to it, for example in `permissions/`.

```json
{"creators": [
 {"id": "example-streamer", "platform": "TWITCH", "channel": "examplestreamer",
  "genre": "fps", "bounty": {"per_clip": 20, "currency": "USD"},
  "settle_minutes": 30, "max_age_days": 14,
  "permission": {"granted_by": "Example Streamer (by email)", "granted_at": "2026-11-20",
                 "evidence": "permissions/example-streamer.eml", "expires": null,
                 "scope": ["vods"], "revoked": false}},
 {"id": "example-tuber", "platform": "YOUTUBE", "channel": "UCxxxxxxxxxxxxxxxxxxxxxx",
  "permission": {"granted_by": "...", "granted_at": "2026-11-28", "evidence": "https://...",
                 "scope": ["vods"]}}
]}
```

| Field | What |
|---|---|
| `id` | short id: lowercase letters, digits, dashes; starts every footage file name |
| `platform` | `TWITCH` or `YOUTUBE` |
| `channel` | the Twitch login (`twitch.tv/<login>`) or the YouTube channel id (`UC` and 22 characters; not the @handle) |
| `permission.granted_by` | who said yes, by name |
| `permission.granted_at` | the day, `YYYY-MM-DD`; nothing published before it is queued |
| `permission.evidence` | the saved message, email or form (a file next to creators.json) or a link to it |
| `permission.expires` | the last day it holds, or null |
| `permission.scope` | what may be clipped: `vods` (past broadcasts), `highlights`, `uploads` (Twitch); default `["vods"]` |
| `permission.revoked` | `true` or the day, when the creator withdraws it; their queued items are blocked |
| `settle_minutes` | wait this long after a broadcast ends before it is ready (default 30) |
| `max_age_days` | leave out VODs older than this (default 14) |
| `genre`, `bounty` | free text and the creator's offer; shown to the user, not checked |

A creator with no `permission` block is polled when `permissions.json` holds a valid grant for the
same id. For credit-only clipping, record them first, then list them here without a block:

```bash
python3 <skill>/scripts/permissions.py --add degen-dalt --name "Degen Dalt" --basis credit-only \
    --platforms TIKTOK,INSTAGRAM,YOUTUBE --credit @handle --link https://twitch.tv/login
```

```json
{"id": "degen-dalt", "platform": "TWITCH", "channel": "login", "scope": ["vods"]}
```

Credit-only has no day of a yes, so any VOD within `max_age_days` is queued. A takedown recorded with
`permissions.py --takedown` blocks the creator here too, whatever the creators file says, and
`--take` writes the creator's id into the campaign's `footage.creator` so the clip checks apply.

`discover.py --check` lists who can be polled and why the others can't.

## Polling

`discover.py --poll`. Twitch needs a free app at dev.twitch.tv/console: set `TWITCH_CLIENT_ID` and
`TWITCH_CLIENT_SECRET`. YouTube needs nothing: the channel's public feed holds its 15 newest
videos, so poll at least daily for a channel that posts often. Shorts are left out.

`--saved <folder>` reads `twitch-<login>.json` (a Helix `/videos` reply) and
`youtube-<channel id>.xml` (the feed) instead of the network: for tests, or when the agent fetched
them another way.

Each item is `waiting` until the broadcast has ended and `settle_minutes` passed (a stream still
live is held), then `ready`. `--list` shows the queue, `--list --all` also taken, skipped and
blocked items, `--skip <item>` drops one.

## Taking a VOD into a campaign

```bash
python3 <skill>/scripts/discover.py --take tw-1001 --into ~/clips/example-streamer-bounty --download
```

The permission is checked again. The VOD's file name, the day it was recorded and its link are
added to that folder's `campaign.json` under `footage.files`, `footage.dates` and
`footage.sources`, so `check_clips.py` accepts the file and the recency rule works. Without
`--download` (or without yt-dlp: `pip install yt-dlp`) it prints the command to run. Then go on
from Step 3 of SKILL.md.

A creator's bounty is a campaign like any other: write its `campaign.json` from what the creator
offered. Someone pays per view or per clip, so every clip carries the paid disclosure.

## Never

- Poll or clip a creator without a permission on file, or past its end, or outside its scope.
- Keep clipping after a creator withdraws: set `revoked` and their queue is blocked.
- Download a subscriber-only or private VOD by signing in as the user.
