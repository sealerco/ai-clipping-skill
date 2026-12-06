# Bounty requests (bounty-request.json) and Content Rewards leads

Two ways a paid clipping job comes in besides a brief the user pastes:

1. **A creator asks to be clipped and pays a bounty.** They fill in `intake/form.html` (a static page
   with no server: the user hosts it anywhere or sends the file) and send back the
   `bounty-request.json` it downloads, or the user writes the file by hand from an email or DM.
2. **A listing on Content Rewards' public Discover page.** Content Rewards has no API for clippers.
   A scraper that reads the public Discover page (for example an Apify Content Rewards actor) exports
   its listings as JSON, and `bounties.py import-cr` stores them as leads. A listing shows the money
   and the platforms; the full rules show only after the user joins, so a lead becomes a campaign
   once the user pastes the brief.

Both are stored, one file each, in `~/.ai-clipping/bounties/` (next to the ledger; `AI_CLIPPING_HOME`
moves it), so every campaign folder sees the same list.

```bash
python3 <skill>/scripts/bounties.py add bounty-request.json        # check and store
python3 <skill>/scripts/bounties.py import-cr discover.json --min-rate 1
python3 <skill>/scripts/bounties.py list [--status new]
python3 <skill>/scripts/bounties.py show <id>
python3 <skill>/scripts/bounties.py accept <id> [--note "..."]
python3 <skill>/scripts/bounties.py decline <id> [--note "..."]
python3 <skill>/scripts/bounties.py convert <id> --out <campaign folder> [--brief brief.txt]
python3 <skill>/scripts/bounties.py done <id>
```

Statuses: `new`, `accepted`, `declined`, `converted`, `done`. Only an accepted request converts.

## Bounties are paid per view

A bounty is a per-1,000-views rate (`bounty.rate_per_1k`), per platform or one for all, with an
optional view minimum, cap per clip and total budget. A flat amount per clip (`bounty.per_clip`) is
kept as a note on the brief next to a rate and left out of every earnings estimate; a request with a
flat amount and no rate is refused.

A bounty is a paid deal, so every clip carries `#ad` first in the caption and "Paid partnership with
<creator>" on screen, like any campaign clip. A request whose words ask to hide that ("don't make it
feel like an ad") is stored with the sentence flagged; `accept` then needs `--note` saying the
creator agreed to the disclosure.

## Fields of bounty-request.json

| Field | What | Example |
|---|---|---|
| `creator.name` | the creator's name as viewers know it; goes into the paid-partnership line (60 characters at most) | `"Example Streamer"` |
| `creator.contact` | how to reach them to confirm and get paid | `"clips@example.com"` |
| `creator.handles` | their own accounts | `{"TWITCH": "examplestreamer"}` |
| `genre`, `title` | for sorting the list; the title becomes the campaign name | `"FPS"`, `"December highlights"` |
| `platforms` | where the clips go: TikTok, Instagram Reels, YouTube Shorts (any spelling of those) | `["TikTok", "Reels"]` |
| `bounty.rate_per_1k` | required: per 1,000 views, one number or per platform | `{"TIKTOK": 1.5, "INSTAGRAM": 1.0}` |
| `bounty.currency` | three-letter code (default USD) | `"USD"` |
| `bounty.min_views`, `bounty.cap_per_clip`, `bounty.budget_total` | optional payout rules | `5000`, `200`, `600` |
| `bounty.per_clip` | a flat amount per clip: a note only, never in estimates | `10` |
| `footage.sources` | channels, VODs or folders that may be clipped (or `footage.files`) | `["https://twitch.tv/examplestreamer/videos"]` |
| `footage.recency_days` | footage this many days old at most, or null | `14` |
| `length` | default 15 to 60 seconds | `{"min_s": 15, "max_s": 60}` |
| `caption.hashtags`, `caption.mentions`, `caption.links` | what every caption holds | `["#examplestreamer"]` |
| `watermark` | text on screen the whole clip (40 characters), or `{"image": "logo.png"}` | `"twitch.tv/examplestreamer"` |
| `bio` | what goes in the bio while live, or null | `null` |
| `dont`, `rules`, `notes` | the creator's own words; they go into `brief.txt` and are scanned like any brief | `["No clips of chat usernames"]` |
| `banned` | words that must not appear in captions | `[]` |
| `deadline` | `YYYY-MM-DD`, or null | `"2026-12-31"` |
| `approval_before_posting` | the creator sees each clip first | `false` |
| `permission` | required: `owns_content: true`, `allows_reposting: true`, `name`, `date` | see the example |

`examples/bounty-request/bounty-request.json` is a complete one.

## What convert writes

For a creator request: `campaign.json` with the creator as `brand`, `marketplace` "direct (creator
bounty request)", the rates per platform, `fee_pct` 0, views counted from posting, `#ad` and "Paid
partnership with <creator>" (or "Paid partnership" for a long name), the creator's sources as the
footage, and `bounty_request` naming the stored request; `brief.txt` with the request in the
creator's own words; and `checklist.md` from the same checks as `campaign.py`.

For a Content Rewards lead (`--brief` with the brief saved after joining): `campaign.json` with the
listing's rates, platforms and budget and `marketplace` "Content Rewards"; the rest is filled from
the brief as for any campaign (`references/campaign-file.md`), then `campaign.py` runs on it.

## Content Rewards export format

`import-cr` reads a JSON list (or `{"items": [...]}`) of listings with these names; other names a
scraper uses for the same thing (`campaign_id`, `rewardPer1k`, `budget_remaining`, `url`) work too:
`campaignId`, `title`, `brand`, `status`, `campaignType` (only `clipping` is kept unless
`--all-types`), `category`, `rewardPer1kUsd`, `totalBudgetUsd`, `budgetRemainingUsd`, `platforms`,
`campaignUrl`, `description`, `requirements`, `scrapedAt`. Importing the same campaign again updates
its numbers. The skill never logs in to Content Rewards and never submits there for the user.
