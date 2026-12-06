# Creator permission records and takedowns (permissions.json)

Every clip shows someone's footage. Before a clip of a creator is cut or posted, the skill needs a
record of who said yes, to what, when, and where the proof is. `campaign.json` names the creator in
`footage.creator`; `campaign.py`, `make_clips.py` and `check_clips.py` block every clip of a creator
without a valid record. Your own content on your own accounts (`own_content`) needs none.

The records are one file for every campaign, next to the ledger: `~/.ai-clipping/permissions.json`
(`AI_CLIPPING_HOME` moves the folder; `AI_CLIPPING_PERMISSIONS` or `--permissions` names another
file). Record grants with `permissions.py --add`; don't hand-edit the file unless you must.

## What counts as a yes

| Basis | What it is | Proof link |
|---|---|---|
| `permission` | the creator, or someone who speaks for them (manager, agency), said yes in writing | the email, DM or message, or a saved screenshot (`--proof-file` keeps its fingerprint) |
| `campaign` | the creator's own paid clipping campaign or bounty (Whop, Content Rewards, a request they sent you) | the campaign page or the request |
| `license` | a license that covers clipping and reposting for money | the license text |
| `public-domain` | footage nobody owns (many NASA videos, for example) | the page that says so |
| `credit-only` | no permission asked: clip first, credit and link the creator in every caption, and stop for good on a claim | none; `--credit @handle` and `--link <their channel>` are required instead |

A creator saying yes in a live chat, a fan account saying "go ahead", or "everyone clips them" is
not a yes: record those as `credit-only`, not `permission`.

**What credit-only means.** Crediting and linking a creator is not permission. A credit-only clip
can still get a copyright claim, have its earnings sent to the rights holder, or count a strike
against the account (YouTube ends a channel at three). Edit the moment into something of your own
(commentary, a compilation with its own structure) rather than reposting it as it was, keep clips
short, and when a creator does say yes in writing, record a `permission` grant with the proof.

```bash
python3 <skill>/scripts/permissions.py --add some-streamer --name "Some Streamer" --basis credit-only \
    --platforms TIKTOK,INSTAGRAM,YOUTUBE --credit @somestreamer --link https://twitch.tv/somestreamer
```

## A record

```json
{"creators": {
  "some-streamer": {
    "name": "Some Streamer",
    "handles": {"TWITCH": "somestreamer", "TIKTOK": "@somestreamer"},
    "grants": [{
      "id": "g1",
      "basis": "permission",
      "granted_by": {"name": "Sam Streamer", "role": "creator", "contact": "sam@example.com"},
      "granted_at": "2026-12-01",
      "expires": "2027-06-01",
      "scope": {"platforms": ["TIKTOK", "INSTAGRAM", "YOUTUBE"], "monetize": true,
                "sources": ["https://twitch.tv/somestreamer"], "credit": "@somestreamer"},
      "proof": {"link": "https://mail.example.com/thread/123"},
      "recorded_at": "2026-12-01T10:00:00+00:00"
    }],
    "revoked": null,
    "takedowns": []
  }
}}
```

| Field | What |
|---|---|
| `granted_by.name`, `.role` | who said yes and in what capacity (creator, manager, agency, brand, rights holder); required |
| `basis` | one of the four above; required |
| `granted_at` | the day they said yes, `YYYY-MM-DD`; a grant isn't valid before it |
| `expires` | the last day it holds, or null |
| `scope.platforms` | the platforms it covers; a post anywhere else is blocked |
| `scope.monetize` | may the clips earn money (campaign payouts, ad revenue)? Every clip this skill posts earns, so `false` blocks them all |
| `scope.sources` | only these channels or videos (a channel link covers the videos under it); empty for all of their content. When set, `footage.sources` in campaign.json must name where the footage comes from, inside these |
| `scope.credit` | a handle every caption must tag, or null; required for credit-only |
| `scope.link` | the creator's channel link every caption must hold, or null; required for credit-only |
| `proof.link` | required (except credit-only): where the yes can be seen again |

## When a clip is blocked

`check_clips.py` gives the reason on the post: no record, no valid grant ("expired on ...",
"revoked by a takedown on ...", "granted from ..., which hasn't come yet", "the grant is missing a
proof link"), a platform the grant doesn't cover, monetized clips when the grant says no money,
footage outside the grant's channels, a caption without the credit handle or the creator's link,
or a creator blocked by a takedown ("blocked for good"). Never work around a
block by changing `footage.creator` or editing the record: ask the creator, record the new yes with
its proof, and run the checks again.

`footage.creator` is one id, or `{"<source file>": "<creator id>"}` when the footage comes from
several creators (a collab stream); every supplied file then needs one.

## Takedowns

When a creator, their team or a platform asks for clips to come down, or a copyright claim
arrives:

```bash
python3 <skill>/scripts/permissions.py --takedown some-streamer --from "Sam Streamer" \
    --reason "wants every clip down" --proof https://mail.example.com/thread/456
```

It records the request, revokes every grant of that creator and **blocks them for good**: no new
grant of any kind is accepted and no clip of their material passes the checks again. It marks their posts in the ledger and writes
`~/.ai-clipping/takedowns/<id>.md`: every post link to delete, with a target of 24 hours from the
request, every submission to withdraw from its campaign, and a reply to send once they're gone.
`--only <post url>` (repeat) limits it to some posts; `--keep-permission` keeps the grants and doesn't block, for a
creator who gave written permission and wants one clip gone but is fine with the rest.

Show the page to the user. The user deletes each post in the app (the skill never deletes a post
itself), then for each: `permissions.py --removed <post url>`. When the last one is removed the
takedown is closed. Posts made before the ledger aren't on the page: tell the user to check each
account by hand for older clips of that creator.

A notice through a platform's copyright form may already have removed the post and can count a
strike against the account. Never repost a removed clip or re-edit it into a new one. If the user
thinks a notice is wrong, they read the platform's counter-notice rules first: that is a legal
statement, and the skill doesn't write it.

## Commands

```bash
python3 <skill>/scripts/permissions.py --add <id> --name ... --granted-by ... --role ... --basis ... \
    --granted-at YYYY-MM-DD --platforms TIKTOK,INSTAGRAM,YOUTUBE --proof https://... \
    [--expires YYYY-MM-DD] [--sources <links>] [--credit @handle] [--no-monetize] \
    [--handle PLATFORM=handle] [--contact ...] [--proof-file <saved copy>] [--note ...]
python3 <skill>/scripts/permissions.py --list
python3 <skill>/scripts/permissions.py --check <id> [--platform TIKTOK]
python3 <skill>/scripts/permissions.py --takedown <id> --from ... --reason ... [--proof ...] \
    [--received <time>] [--only <post url>] [--keep-permission]
python3 <skill>/scripts/permissions.py --removed <post url>
```
