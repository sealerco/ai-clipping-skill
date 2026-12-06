#!/usr/bin/env python3
"""Bounty requests: creators who want to be clipped, and pay for it, send a request; this turns it
into a campaign the rest of the skill runs.

    python3 scripts/bounties.py add request.json [more.json ...]   # check and store new requests
    python3 scripts/bounties.py list [--status new]                 # every request, newest first
    python3 scripts/bounties.py show <id>                           # one request in full
    python3 scripts/bounties.py accept <id> [--note "..."]          # you'll clip it
    python3 scripts/bounties.py decline <id> [--note "..."]         # you won't
    python3 scripts/bounties.py convert <id> --out <folder>         # campaign.json + brief.txt, checked
    python3 scripts/bounties.py done <id> [--note "..."]            # the bounty is finished
    python3 scripts/bounties.py import-cr discover.json [--min-rate 1]   # Content Rewards listings as leads

A request is one JSON file in the format of references/bounty-request.md, written by hand or
downloaded from intake/form.html. Stored requests live in <home>/bounties/<id>.json, next to the
ledger (~/.ai-clipping, or AI_CLIPPING_HOME), so every campaign folder sees the same list.

add refuses a request without the creator's permission to clip and repost their content, without a
bounty, or with nothing to clip. A request whose words ask to hide that the clips are paid is
stored with those sentences flagged: a bounty is a paid deal, so its clips carry #ad and the
on-screen disclosure like any campaign clip.

convert works on an accepted request. It writes campaign.json (the creator is the brand, the bounty
is the payout, the creator's channels are the footage) and brief.txt (the request in the creator's
own words), then runs the same checks as campaign.py and writes checklist.md. The user confirms the
checklist before any clip is cut, as with any campaign.

Exit code 0 on success, 1 on a refused request or a campaign with errors.
"""
import argparse, json, os, re, sys

sys.dont_write_bytecode = True   # nothing is ever written into the skill's own folder
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cliplib import (LIMITS, PLATFORMS, ENGAGEMENT_BAIT, ENGAGEMENT_SOFT, LOCATION_TRICKS, asks_for, die,  # noqa: E402
                     guard, hashtags, hide_ad_hits, iso, is_num, mentions, money, now_utc, read_json, rel, slug,
                     user_home, valid_id, write_json, write_text)

STATUSES = ("new", "accepted", "declined", "converted", "done")
MOVES = {"accept": ("accepted", ("new", "declined")), "decline": ("declined", ("new", "accepted")),
         "done": ("done", ("accepted", "converted"))}
PLATFORM_NAMES = {"tiktok": "TIKTOK", "instagram": "INSTAGRAM", "reels": "INSTAGRAM", "instagram reels": "INSTAGRAM",
                  "ig": "INSTAGRAM", "youtube": "YOUTUBE", "shorts": "YOUTUBE", "youtube shorts": "YOUTUBE",
                  "yt": "YOUTUBE"}
MARKETPLACE = "direct (creator bounty request)"


def requests_dir():
    return os.path.join(user_home(), "bounties")


def plat(name):
    """TIKTOK, INSTAGRAM or YOUTUBE from what a creator typed ("Reels", "yt shorts"), or None."""
    if not isinstance(name, str):
        return None
    n = " ".join(name.strip().lower().split())
    if n.upper() in PLATFORMS:
        return n.upper()
    return PLATFORM_NAMES.get(n)


def text_list(v):
    """A list of non-empty strings from a list or from text with one item per line or comma."""
    if isinstance(v, str):
        v = re.split(r"[\n,]", v)
    if not isinstance(v, list):
        return []
    return [" ".join(x.split()) for x in v if isinstance(x, str) and x.strip()]


def check_request(r):
    """(errors, warnings) for one request: plain sentences that name the field."""
    errs, warns = [], []
    if not isinstance(r, dict):
        return ["a request is one JSON object (see references/bounty-request.md)"], []
    cr = r.get("creator")
    if not isinstance(cr, dict) or not isinstance(cr.get("name"), str) or not cr["name"].strip():
        errs.append("creator.name: the creator's name as viewers know it (it goes into the paid-partnership line)")
    elif len(cr["name"].strip()) > 60:
        errs.append("creator.name: 60 characters at most")
    if isinstance(cr, dict) and not (isinstance(cr.get("contact"), str) and cr["contact"].strip()):
        errs.append("creator.contact: how to reach the creator (email, Discord or a handle) to confirm and get paid")
    if isinstance(cr, dict) and cr.get("handles") is not None and not (
            isinstance(cr["handles"], dict) and all(isinstance(v, str) for v in cr["handles"].values())):
        errs.append("creator.handles: {\"TWITCH\": \"name\", \"TIKTOK\": \"@name\"}, the creator's own accounts")

    perm = r.get("permission")
    if not isinstance(perm, dict) or perm.get("owns_content") is not True or perm.get("allows_reposting") is not True:
        errs.append("permission: the creator must say they own the content (owns_content: true) and allow it to be "
                    "clipped and posted on your accounts (allows_reposting: true). Without both, the clips can be "
                    "taken down for copyright and the accounts struck")
    elif not (isinstance(perm.get("name"), str) and perm["name"].strip()):
        errs.append("permission.name: the name of the person giving permission")

    plats = r.get("platforms")
    if not isinstance(plats, list) or not plats:
        errs.append(f"platforms: a list of where the clips go: {', '.join(LIMITS[p]['label'] for p in PLATFORMS)}")
    else:
        for p in plats:
            if plat(p) is None:
                errs.append(f"platforms: \"{p}\" isn't one this skill posts to ({', '.join(PLATFORMS)})")

    b = r.get("bounty")
    if not isinstance(b, dict):
        errs.append("bounty: what the creator pays, like {\"rate_per_1k\": 1.0, \"budget_total\": 500}")
        b = {}
    rate = b.get("rate_per_1k")
    rates = []
    if isinstance(rate, dict):
        for k, v in rate.items():
            if plat(k) is None or not is_num(v, 0):
                errs.append(f"bounty.rate_per_1k: {k}: a platform name and a number of 0 or more")
            else:
                rates.append(v)
    elif rate is not None:
        if is_num(rate, 0):
            rates.append(rate)
        else:
            errs.append("bounty.rate_per_1k: dollars per 1,000 views, a number of 0 or more, or per platform "
                        "{\"TIKTOK\": 1.0}")
    for k in ("per_clip", "min_views", "cap_per_clip", "budget_total", "max_clips"):
        if b.get(k) is not None and not is_num(b.get(k), 0):
            errs.append(f"bounty.{k}: a number of 0 or more, or left out")
    if b.get("cap_per_clip") == 0:
        errs.append("bounty.cap_per_clip: 0 would pay nothing; leave it out when there is no cap")
    if b and not any(x > 0 for x in rates):
        errs.append("bounty.rate_per_1k: bounties are paid per 1,000 views. Ask the creator for a rate (a flat "
                    "per_clip amount alone isn't supported yet; given next to a rate it is kept as a note)")
    if is_num(b.get("per_clip")) and b["per_clip"] > 0:
        warns.append("bounty.per_clip: a flat amount per clip is kept as a note on the brief and left out of the "
                     "earnings estimate, which counts the per-view rate only")
    if b.get("currency") is not None and not (isinstance(b["currency"], str) and re.fullmatch(r"[A-Z]{3}", b["currency"])):
        errs.append("bounty.currency: a three-letter code like USD, CAD or EUR")
    if not (is_num(b.get("budget_total")) and b["budget_total"] > 0) and not is_num(b.get("max_clips"), 1):
        warns.append("bounty: no budget_total or max_clips, so nothing limits how many clips the creator pays for. "
                     "Agree a limit with the creator before you accept")

    ft = r.get("footage")
    if not isinstance(ft, dict) or not (text_list(ft.get("sources")) or text_list(ft.get("files"))):
        errs.append("footage.sources: the channels, VODs or folders you may clip from (links), or footage.files")
    elif ft.get("recency_days") is not None and not is_num(ft.get("recency_days"), 1):
        errs.append("footage.recency_days: how many days old the footage may be, or null")

    ln = r.get("length")
    if ln is not None and not (isinstance(ln, dict) and is_num(ln.get("min_s"), 1) and is_num(ln.get("max_s"), 1)
                               and ln["max_s"] > ln["min_s"]):
        errs.append("length: {\"min_s\": 15, \"max_s\": 60}, or left out for 15 to 60 seconds")
    cap = r.get("caption")
    if cap is not None and not isinstance(cap, dict):
        errs.append("caption: {\"hashtags\": [...], \"mentions\": [...], \"links\": [...]}")
    elif isinstance(cap, dict):
        for t in text_list(cap.get("hashtags")):
            if hashtags(t if t.startswith("#") else "#" + t) != [t if t.startswith("#") else "#" + t]:
                errs.append(f"caption.hashtags: \"{t}\" isn't one hashtag")
        for t in text_list(cap.get("mentions")):
            if mentions(t if t.startswith("@") else "@" + t) != [t if t.startswith("@") else "@" + t]:
                errs.append(f"caption.mentions: \"{t}\" isn't one handle")
    wm = r.get("watermark")
    if wm is not None and not (isinstance(wm, str) and 0 < len(wm.strip()) <= 40) and not (
            isinstance(wm, dict) and (wm.get("text") or wm.get("image"))):
        errs.append("watermark: text of 40 characters at most, {\"image\": \"logo.png\"} for a logo, or null")
    if r.get("deadline") is not None and not (isinstance(r["deadline"], str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", r["deadline"])):
        errs.append("deadline: YYYY-MM-DD, or null")
    if r.get("approval_before_posting") is not None and not isinstance(r["approval_before_posting"], bool):
        errs.append("approval_before_posting: true when the creator wants to see each clip before it goes out")
    return errs, warns


def flags(r):
    """Sentences in the creator's own words that ask to hide the ad, or for bought engagement."""
    text = request_words(r)
    hide = [s for s, _ in hide_ad_hits(text, brief=True)]
    bait = [s for s, _ in asks_for(text, ENGAGEMENT_BAIT + ENGAGEMENT_SOFT + LOCATION_TRICKS)]
    return hide, bait


def request_words(r):
    """Everything the creator wrote in their own words, one item per line."""
    parts = text_list(r.get("rules")) + text_list(r.get("dont"))
    if isinstance(r.get("notes"), str):
        parts.append(r["notes"].strip())
    return "\n".join(p for p in parts if p)


def new_id(r, taken):
    name = (r.get("creator") or {}).get("name", "")
    base = slug(f"{name} {r.get('title') or 'bounty'}")[:60].strip("-") or "bounty"
    stamp = now_utc().strftime("%Y%m%d")
    i, rid = 1, f"{base}-{stamp}"
    while rid in taken:
        i += 1
        rid = f"{base}-{stamp}-{i}"
    return rid


def stored():
    """{id: record} for every stored request."""
    d = requests_dir()
    out = {}
    if not os.path.isdir(d):
        return out
    for f in sorted(os.listdir(d)):
        if f.endswith(".json"):
            rec = read_json(os.path.join(d, f), "a stored bounty request")
            if isinstance(rec, dict) and isinstance(rec.get("id"), str):
                out[rec["id"]] = rec
    return out


def get(rid):
    if not valid_id(rid):
        die(f"\"{rid}\" isn't a request id. bounties.py list shows them")
    path = os.path.join(requests_dir(), rid + ".json")
    if not os.path.isfile(path):
        die(f"no request {rid}. bounties.py list shows the stored ones")
    return read_json(path, "a stored bounty request")


def save(rec):
    write_json(os.path.join(requests_dir(), rec["id"] + ".json"), rec)


def same_request(a, b):
    return json.dumps(a, sort_keys=True, ensure_ascii=False) == json.dumps(b, sort_keys=True, ensure_ascii=False)


def bounty_text(r):
    b = r.get("bounty") or {}
    cur = b.get("currency") or "USD"
    out = []
    flat = f" (plus {money(b['per_clip'], cur)} per clip, not in estimates)" if is_num(b.get("per_clip")) and b["per_clip"] > 0 else ""
    rate = b.get("rate_per_1k")
    if isinstance(rate, dict):
        out += [f"{money(v, cur)} per 1,000 views on {LIMITS[plat(k)]['label']}" for k, v in rate.items()
                if plat(k) and is_num(v) and v > 0]
    elif is_num(rate) and rate > 0:
        out.append(f"{money(rate, cur)} per 1,000 views")
    if is_num(b.get("min_views")) and b["min_views"] > 0:
        out.append(f"from {int(b['min_views']):,} views")
    if is_num(b.get("cap_per_clip")):
        out.append(f"at most {money(b['cap_per_clip'], cur)} a clip")
    if is_num(b.get("max_clips")):
        out.append(f"up to {int(b['max_clips'])} clips")
    if is_num(b.get("budget_total")):
        out.append(f"budget {money(b['budget_total'], cur)}")
    return (", ".join(out) or "no bounty") + flat


# ---- Content Rewards listings (leads): the public Discover page has no API, so a listing comes in as
# a file: an export of a scraper that reads Discover (Apify's Content Rewards actors) or any JSON list
# with the same field names. A listing has the money and the platforms; its full rules show only
# after you join, so a lead becomes a campaign once you paste the brief.

CR_PLATFORMS = {"tiktok": "TIKTOK", "instagram": "INSTAGRAM", "youtube": "YOUTUBE", "reels": "INSTAGRAM",
                "shorts": "YOUTUBE"}


def first(d, *keys):
    for k in keys:
        if d.get(k) not in (None, ""):
            return d[k]
    return None


def number(v):
    """A dollar amount from 1.5, "1.50" or "$1.50 / 1K"; None when there is none."""
    if is_num(v, 0):
        return float(v)
    if isinstance(v, str):
        m = re.search(r"\d[\d,]*(?:\.\d+)?", v)
        if m:
            return float(m.group(0).replace(",", ""))
    return None


def cr_listing(item):
    """One listing in a fixed shape, or None when it isn't one."""
    if not isinstance(item, dict):
        return None
    cid = first(item, "campaignId", "campaign_id", "id")
    title = first(item, "title", "name")
    if not isinstance(cid, (str, int)) or not isinstance(title, str):
        return None
    plats = []
    for p in item.get("platforms") or []:
        q = CR_PLATFORMS.get(str(p).strip().lower())
        if q and q not in plats:
            plats.append(q)
    url = first(item, "campaignUrl", "campaign_url", "url")
    return {"campaign_id": str(cid), "title": " ".join(title.split()), "brand": first(item, "brand", "brandName"),
            "status": first(item, "status"), "type": first(item, "campaignType", "campaign_type", "type"),
            "category": first(item, "category"),
            "rate_per_1k": number(first(item, "rewardPer1kUsd", "rewardPer1k", "reward_per_1k", "rate_per_1k")),
            "budget_total": number(first(item, "totalBudgetUsd", "totalBudget", "budget_total")),
            "budget_remaining": number(first(item, "budgetRemainingUsd", "budgetRemaining", "budget_remaining")),
            "platforms": plats, "other_platforms": [str(p) for p in item.get("platforms") or []
                                                    if not CR_PLATFORMS.get(str(p).strip().lower())],
            "url": url if isinstance(url, str) else None,
            "description": first(item, "description"), "requirements": first(item, "requirements"),
            "read_at": first(item, "scrapedAt", "scraped_at")}


def lead_text(L):
    cur = "USD"
    bits = [f"{money(L['rate_per_1k'], cur)} per 1,000 views" if L.get("rate_per_1k") is not None else "rate not shown"]
    if L.get("budget_remaining") is not None:
        bits.append(f"{money(L['budget_remaining'], cur)} left" +
                    (f" of {money(L['budget_total'], cur)}" if L.get("budget_total") is not None else ""))
    return ", ".join(bits)


def cmd_import_cr(a):
    data = read_json(a.file, "a Content Rewards export")
    if isinstance(data, dict):
        data = first(data, "items", "campaigns", "data", "results") or [data]
    if not isinstance(data, list):
        die(f"{rel(a.file)} should hold a list of campaigns (an export of a Content Rewards Discover scraper)")
    have = stored()
    by_cid = {(x.get("lead") or {}).get("campaign_id"): x for x in have.values() if x.get("source") == "content-rewards"}
    if not any(cr_listing(i) for i in data):
        die(f"{rel(a.file)} holds no Content Rewards listing (each needs a campaignId and a title). Is it a "
            "Discover scraper export?")
    new = upd = skip = 0
    now = iso(now_utc())
    for item in data:
        L = cr_listing(item)
        if L is None:
            skip += 1
            continue
        if L["type"] and str(L["type"]).lower() not in ("clipping", "clip", "clips") and not a.all_types:
            skip += 1
            continue
        if a.min_rate is not None and (L["rate_per_1k"] or 0) < a.min_rate:
            skip += 1
            continue
        old = by_cid.get(L["campaign_id"])
        if old:
            old["lead"] = L
            old.setdefault("history", []).append({"at": now, "status": old.get("status"), "note": "numbers updated"})
            save(old)
            upd += 1
            continue
        rid = new_id({"creator": {"name": L["brand"] or "content-rewards"}, "title": L["title"]}, have)
        rec = {"id": rid, "received_at": now, "status": "new", "source": "content-rewards",
               "source_file": os.path.basename(a.file), "history": [{"at": now, "status": "new", "note": "imported"}],
               "flags": {"hide_ad": [], "bait": []}, "campaign_folder": None, "lead": L}
        save(rec)
        have[rid] = by_cid[L["campaign_id"]] = rec
        new += 1
        print(f"{rid}: {L['title']} ({L['brand'] or 'brand not shown'}), {lead_text(L)}")
    print(f"{new} new, {upd} updated, {skip} skipped -> {rel(requests_dir())}")
    if new:
        print("these are leads: join a campaign on Content Rewards to read its full brief, then "
              "bounties.py accept <id> and convert it with --brief <the pasted brief>")


# ---- commands

def cmd_add(a):
    have = stored()
    bad = 0
    for path in a.files:
        r = read_json(path, "a bounty request")
        errs, warns = check_request(r)
        if errs:
            bad += 1
            print(f"{rel(path)}: refused")
            for e in errs:
                print(f"  error: {e}")
            continue
        dup = next((rec["id"] for rec in have.values() if same_request(rec.get("request"), r)), None)
        if dup:
            print(f"{rel(path)}: already stored as {dup}")
            continue
        rid = new_id(r, have)
        hide, bait = flags(r)
        now = iso(now_utc())
        rec = {"id": rid, "received_at": now, "status": "new", "source_file": os.path.basename(path),
               "history": [{"at": now, "status": "new", "note": "added"}], "flags": {"hide_ad": hide, "bait": bait},
               "campaign_folder": None, "request": r}
        save(rec)
        have[rid] = rec
        print(f"{rel(path)}: stored as {rid} ({r['creator']['name']}, {bounty_text(r)})")
        for w in warns:
            print(f"  warning: {w}")
        for s in hide:
            print(f"  never followed: \"{s}\". A bounty is paid, so every clip says so on screen and with #ad first "
                  "in the caption. Tell the creator before you accept")
        for s in bait:
            print(f"  never done: \"{s}\". No bought or arranged engagement and no location tricks")
    print(f"-> {rel(requests_dir())}")
    if bad:
        print(f"{bad} request(s) refused: send the creator the errors above, or fix the file and add it again")
    sys.exit(1 if bad else 0)


def cmd_list(a):
    recs = sorted(stored().values(), key=lambda x: x.get("received_at") or "", reverse=True)
    if a.status:
        recs = [x for x in recs if x.get("status") == a.status]
    if not recs:
        print("no bounty requests" + (f" with status {a.status}" if a.status else "") +
              ". Add one with: bounties.py add request.json")
        return
    for x in recs:
        if x.get("source") == "content-rewards":
            L = x.get("lead") or {}
            plats = "/".join(LIMITS[p]["label"].split()[-1] for p in L.get("platforms") or [])
            print(f"{x['id']}  {x.get('status', '?'):9}  [Content Rewards] {L.get('title')} "
                  f"({L.get('brand') or 'brand not shown'}, {L.get('category') or 'no category'}), {plats or 'no platform shown'}: "
                  f"{lead_text(L)}")
            continue
        r = x.get("request") or {}
        plats = "/".join(LIMITS[p]["label"].split()[-1] for p in (plat(q) for q in r.get("platforms") or []) if p)
        flag = " [asks to hide the ad]" if (x.get("flags") or {}).get("hide_ad") else ""
        due = f", deadline {r['deadline']}" if r.get("deadline") else ""
        print(f"{x['id']}  {x.get('status', '?'):9}  {(r.get('creator') or {}).get('name', '?')}"
              f" ({r.get('genre') or 'no genre'}), {plats}: {bounty_text(r)}{due}{flag}")


def cmd_show(a):
    x = get(a.id)
    if x.get("source") == "content-rewards":
        print(f"# {x['id']}: Content Rewards lead, {x.get('status')}")
        for h in x.get("history") or []:
            print(f"  {h.get('at')}  {h.get('status')}" + (f": {h['note']}" if h.get("note") else ""))
        print(json.dumps(x.get("lead"), ensure_ascii=False, indent=1))
        return
    r = x.get("request") or {}
    print(f"received {x.get('received_at')}; bounty: {bounty_text(r)}")
    if x.get("campaign_folder"):
        print(f"campaign folder: {x['campaign_folder']}")
    for h in x.get("history") or []:
        print(f"  {h.get('at')}  {h.get('status')}" + (f": {h['note']}" if h.get("note") else ""))
    print(json.dumps(r, ensure_ascii=False, indent=1))


def move(a, verb):
    x = get(a.id)
    to, allowed = MOVES[verb]
    if x.get("status") == to:
        print(f"{x['id']} is already {to}")
        return
    if x.get("status") not in allowed:
        die(f"{x['id']} is {x.get('status')}; only a request that is {' or '.join(allowed)} can be marked {to}")
    if verb == "accept" and (x.get("flags") or {}).get("hide_ad") and not a.note:
        die(f"{x['id']} asks to hide that the clips are paid. Tell the creator every clip is disclosed (#ad and the "
            "paid-partnership line), then accept with --note saying they agreed")
    x["status"] = to
    x.setdefault("history", []).append({"at": iso(now_utc()), "status": to, "note": a.note or ""})
    save(x)
    print(f"{x['id']}: {to}")
    if to == "accepted":
        print(f"next: bounties.py convert {x['id']} --out <campaign folder>")


def to_campaign(rec, today):
    """campaign.json for a stored request (see references/campaign-file.md)."""
    r = rec["request"]
    b = r.get("bounty") or {}
    name = " ".join(r["creator"]["name"].split())
    plats = []
    for p in r.get("platforms") or []:
        if plat(p) and plat(p) not in plats:
            plats.append(plat(p))
    rate = b.get("rate_per_1k")
    pc = {}
    for p in plats:
        if isinstance(rate, dict):
            v = next((v for k, v in rate.items() if plat(k) == p), 0)
        else:
            v = rate if is_num(rate, 0) else 0
        pc[p] = {"rate_per_1k": float(v)}
    cap = r.get("caption") if isinstance(r.get("caption"), dict) else {}
    line = f"Paid partnership with {name}"
    ft = r.get("footage") or {}
    files = text_list(ft.get("files"))
    sources = text_list(ft.get("sources"))
    wm = r.get("watermark")
    budget = b.get("budget_total") if is_num(b.get("budget_total")) else None
    c = {
        "id": rec["id"],
        "name": (r.get("title") or f"{name} clip bounty").strip(),
        "brand": name,
        "marketplace": MARKETPLACE,
        "bounty_request": rec["id"],
        "brief_file": "brief.txt",
        "brief_date": today,
        "currency": b.get("currency") or "USD",
        "platforms": pc,
        "min_payout": None,
        "min_views": int(b["min_views"]) if is_num(b.get("min_views")) and b["min_views"] > 0 else None,
        "cap_per_clip": b.get("cap_per_clip") if is_num(b.get("cap_per_clip")) else None,
        "budget_total": budget,
        "budget_remaining": budget,
        "budget_checked_at": iso(now_utc()) if budget is not None else None,
        "fee_pct": 0,
        "window_days": int(r["window_days"]) if is_num(r.get("window_days"), 1) else 30,
        "window_from": "post",
        "days_live": int(r["days_live"]) if is_num(r.get("days_live"), 1) else 30,
        "submit_within_minutes": None,
        "caption": {
            "disclosure": "#ad",
            "hashtags": [t if t.startswith("#") else "#" + t for t in text_list(cap.get("hashtags"))],
            "mentions": [t if t.startswith("@") else "@" + t for t in text_list(cap.get("mentions"))],
            "links": text_list(cap.get("links")),
        },
        "on_screen": {"disclosure": line if len(line) <= 48 else "Paid partnership", "disclosure_seconds": 4,
                      "watermark": (wm.strip() if isinstance(wm, str) else wm) or None},
        "bio": r.get("bio") if isinstance(r.get("bio"), str) and r["bio"].strip() else None,
        "length": r.get("length") or {"min_s": 15, "max_s": 60},
        "aspect": "9:16",
        "footage": {"allowed": f"{name}'s own content from the sources in the request" +
                    (", supplied files only" if files and not sources else ""),
                    "files": files, "sources": sources,
                    "recency_days": int(ft["recency_days"]) if is_num(ft.get("recency_days"), 1) else None},
        "audience": None,
        "engagement_min": None,
        "proof": text_list(r.get("proof")),
        "approval_before_posting": r.get("approval_before_posting") is True,
        "required_sound": None,
        "banned": text_list(r.get("banned")),
        "deadline": r.get("deadline"),
    }
    return c


def brief_text(rec):
    """The request as a brief, in the creator's own words where they wrote some: campaign.py reads it for
    sentences that ask to hide the ad."""
    r = rec["request"]
    cr = r["creator"]
    cap = r.get("caption") if isinstance(r.get("caption"), dict) else {}
    ft = r.get("footage") or {}
    perm = r.get("permission") or {}
    ln = r.get("length") or {}
    lines = [f"Bounty request {rec['id']}, received {rec.get('received_at')}.", "",
             f"{cr['name']}" + (f" ({r['genre']})" if r.get("genre") else "") + " wants to be clipped.",
             f"Contact: {cr.get('contact')}."]
    hs = cr.get("handles") or {}
    if hs:
        lines.append("Accounts: " + ", ".join(f"{k} {v}" for k, v in hs.items()) + ".")
    lines += ["", f"Bounty: {bounty_text(r)}.",
              "Platforms: " + ", ".join(LIMITS[p]["label"] for p in (plat(q) for q in r.get("platforms") or []) if p) + ".",
              "", "Footage: " + ", ".join(text_list(ft.get("sources")) + text_list(ft.get("files"))) + "."]
    if is_num(ft.get("recency_days")):
        lines.append(f"Footage from the last {int(ft['recency_days'])} days only.")
    if ln:
        lines.append(f"Clips {ln.get('min_s')} to {ln.get('max_s')} seconds.")
    for k, what in (("hashtags", "Hashtags"), ("mentions", "Tag"), ("links", "Link")):
        if text_list(cap.get(k)):
            lines.append(f"{what}: {', '.join(text_list(cap.get(k)))}.")
    if r.get("watermark"):
        wm = r["watermark"]
        lines.append(f"On screen for the whole clip: {wm if isinstance(wm, str) else wm.get('text') or wm.get('image')}.")
    if r.get("bio"):
        lines.append(f"Bio while live: {r['bio']}.")
    if r.get("deadline"):
        lines.append(f"Deadline: {r['deadline']}.")
    words = request_words(r)
    if words:
        lines += ["", "In the creator's words:", words]
    lines += ["", f"Permission: {perm.get('name')} owns this content and allows it to be clipped and posted"
              + (f" ({perm['statement']})" if isinstance(perm.get("statement"), str) and perm["statement"].strip() else "")
              + (f", given {perm['date']}" if perm.get("date") else "") + "."]
    return "\n".join(lines) + "\n"


def record_grant(x, camp):
    """The creator's own request is their yes: record it in permissions.json as a `campaign` grant (proof: the
    stored request and its fingerprint) and return the creator id that campaign.json names under footage."""
    import permissions as pm
    r = x["request"]
    cr = r["creator"]
    cid = slug(cr["name"])[:80].strip("-") or slug(x["id"])[:80].strip("-")
    path = pm.permissions_path()
    reg = pm.load_permissions(path)
    rec = reg["creators"].get(cid)
    b = pm.blocked(rec)
    if b:
        die(f"{cr['name']} ({cid}) is blocked for good since a takedown on {str(b.get('at'))[:10]}: their material is "
            "never clipped again, even on their own request. Decline the request")
    if rec and any(isinstance(g, dict) and (g.get("proof") or {}).get("request") == x["id"] for g in rec.get("grants", [])):
        return cid
    perm = r.get("permission") or {}
    when = perm.get("date") if pm._day(perm.get("date")) else str(x.get("received_at") or iso(now_utc()))[:10]
    mention = (camp["caption"]["mentions"] or [None])[0]
    rpath = os.path.join(requests_dir(), x["id"] + ".json")
    grant = {"basis": "campaign",
             "granted_by": {"name": " ".join(str(perm.get("name") or cr["name"]).split()), "role": "creator",
                            "contact": cr.get("contact")},
             "granted_at": when, "expires": None,
             "scope": {"platforms": list(camp["platforms"]), "monetize": True,
                       "sources": [s for s in camp["footage"]["sources"] if pm._link(s)],
                       "credit": mention if mention and mentions(mention) == [mention] else None, "link": None},
             "proof": {"request": x["id"], "file": rpath, "sha256": pm.sha256(rpath)},
             "note": "their own bounty request (bounties.py)", "recorded_at": iso(now_utc())}
    probs = pm.grant_problems(grant)
    if probs:
        die(f"{x['id']} can't be recorded as {cr['name']}'s permission: missing " + "; ".join(probs))
    rec = reg["creators"].setdefault(cid, {"name": cr["name"], "handles": {}, "grants": [], "takedowns": []})
    for k, v in (cr.get("handles") or {}).items():
        rec.setdefault("handles", {})[plat(k) or str(k).strip().upper()] = v
    rec.setdefault("grants", [])
    grant["id"] = f"g{len(rec['grants']) + 1}"
    rec["grants"].append(grant)
    pm.save_ledger(path, reg, pm.WHAT)
    print(f"recorded: {cr['name']} ({cid}) grant {grant['id']}, their own bounty request -> {rel(path)}")
    return cid


def cmd_convert(a):
    x = get(a.id)
    if x.get("status") not in ("accepted", "converted"):
        die(f"{x['id']} is {x.get('status')}. Accept it first (bounties.py accept {x['id']}), after you agree the "
            "bounty with the creator")
    if x.get("source") == "content-rewards":
        return convert_lead(x, a)
    errs, _ = check_request(x.get("request"))
    if errs:
        die(f"{x['id']} no longer passes the request checks: {errs[0]}")
    out = os.path.abspath(a.out)
    cpath = os.path.join(out, "campaign.json")
    if os.path.exists(cpath) and not a.force:
        old = read_json(cpath, "the campaign file")
        if not (isinstance(old, dict) and old.get("bounty_request") == x["id"]):
            die(f"{rel(cpath)} already holds another campaign. Pick an empty folder for this request")
        if not a.force:
            die(f"{rel(cpath)} was already written for {x['id']}. Add --force to write it again from the request "
                "(your edits to it are replaced)")
    camp = to_campaign(x, now_utc().strftime("%Y-%m-%d"))
    camp["footage"]["creator"] = record_grant(x, camp)
    write_json(cpath, camp)
    write_text(os.path.join(out, "brief.txt"), brief_text(x))
    wm = camp["on_screen"]["watermark"]
    if isinstance(wm, dict) and wm.get("image"):
        print(f"note: save the creator's logo as {os.path.join(rel(out), wm['image'])} before cutting")
    import campaign as cp
    info = cp.load(cpath)
    md = cp.report(info, cpath)
    write_text(os.path.join(out, "checklist.md"), md)
    print(md.rstrip())
    print()
    x["status"] = "converted"
    x["campaign_folder"] = out
    x.setdefault("history", []).append({"at": iso(now_utc()), "status": "converted", "note": rel(out)})
    save(x)
    errs = [i for i in info["issues"] if i[0] == "error"]
    print(f"{x['id']}: campaign.json, brief.txt, checklist.md -> {rel(out)} ({len(errs)} error(s))")
    if not errs:
        print("next: show this checklist to the user and wait for them to confirm it before cutting clips. "
              "Run the other scripts from that folder")
    sys.exit(1 if errs else 0)


def lead_campaign(x, today):
    """A campaign.json started from a listing: the money and platforms it shows. The rules come from
    the brief you paste after joining; the agent fills them in from it, as for any campaign."""
    L = x["lead"]
    rate = L.get("rate_per_1k") or 0.0
    brand = L.get("brand") or ""
    return {"id": x["id"], "name": L["title"], "brand": brand, "marketplace": "Content Rewards",
            "content_rewards_url": L.get("url"), "bounty_request": x["id"], "brief_file": "brief.txt",
            "brief_date": today, "currency": "USD",
            "platforms": {p: {"rate_per_1k": rate} for p in L.get("platforms") or []},
            "min_payout": None, "cap_per_clip": None, "budget_total": L.get("budget_total"),
            "budget_remaining": L.get("budget_remaining"),
            "budget_checked_at": L.get("read_at") or iso(now_utc()),
            "fee_pct": None, "window_days": None, "window_from": "threshold", "days_live": None,
            "submit_within_minutes": None,
            "caption": {"disclosure": "#ad", "hashtags": [], "mentions": [], "links": []},
            "on_screen": {"disclosure": f"Paid partnership with {brand}" if brand and len(brand) <= 26 else "Ad",
                          "disclosure_seconds": 4, "watermark": None},
            "bio": None, "length": None, "aspect": "9:16",
            "footage": {"allowed": None, "files": [], "sources": [], "recency_days": None},
            "audience": None, "engagement_min": None, "proof": [], "approval_before_posting": False,
            "required_sound": None, "banned": []}


def convert_lead(x, a):
    if not a.brief:
        die(f"{x['id']} is a Content Rewards listing: its rules show only after you join. Join it at "
            f"{(x.get('lead') or {}).get('url') or 'contentrewards.com'}, save the brief as a text file and add "
            "--brief <that file>")
    with open(a.brief, encoding="utf-8-sig", errors="replace") as fh:
        brief = fh.read()
    out = os.path.abspath(a.out)
    cpath = os.path.join(out, "campaign.json")
    if os.path.exists(cpath) and not a.force:
        die(f"{rel(cpath)} already exists. Pick an empty folder, or add --force to write it again")
    camp = lead_campaign(x, now_utc().strftime("%Y-%m-%d"))
    write_json(cpath, camp)
    write_text(os.path.join(out, "brief.txt"), brief)
    import campaign as cp
    info = cp.load(cpath)
    write_text(os.path.join(out, "checklist.md"), cp.report(info, cpath))
    x["status"] = "converted"
    x["campaign_folder"] = out
    x.setdefault("history", []).append({"at": iso(now_utc()), "status": "converted", "note": rel(out)})
    save(x)
    errs = [i for i in info["issues"] if i[0] == "error"]
    print(f"{x['id']}: campaign.json (rates, budget and platforms from the listing), brief.txt -> {rel(out)}")
    for _, field, msg in errs:
        print(f"  to fill from the brief: {field}: {msg}")
    print("next: read brief.txt and fill in the rest of campaign.json (references/campaign-file.md), then run "
          "campaign.py campaign.json from that folder and show the user the checklist")
    sys.exit(0)


def main():
    ap = argparse.ArgumentParser(description="Store bounty requests from creators and turn them into campaigns.")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("add", help="check and store request files")
    p.add_argument("files", nargs="+")
    p = sub.add_parser("list", help="every stored request")
    p.add_argument("--status", choices=STATUSES)
    p = sub.add_parser("show", help="one request in full")
    p.add_argument("id")
    for verb in MOVES:
        p = sub.add_parser(verb, help=f"mark a request {MOVES[verb][0]}")
        p.add_argument("id")
        p.add_argument("--note")
    p = sub.add_parser("convert", help="write campaign.json, brief.txt and checklist.md for an accepted request")
    p.add_argument("id")
    p.add_argument("--out", required=True, help="the campaign folder")
    p.add_argument("--force", action="store_true", help="write campaign.json again from the request")
    p.add_argument("--brief", help="for a Content Rewards lead: the brief you saved after joining")
    p = sub.add_parser("import-cr", help="import Content Rewards listings (a Discover scraper export) as leads")
    p.add_argument("file")
    p.add_argument("--min-rate", type=float, help="skip listings paying less than this per 1,000 views")
    p.add_argument("--all-types", action="store_true", help="keep UGC and other non-clipping campaigns too")
    a = ap.parse_args()
    if a.cmd == "add":
        cmd_add(a)
    elif a.cmd == "list":
        cmd_list(a)
    elif a.cmd == "show":
        cmd_show(a)
    elif a.cmd in MOVES:
        move(a, a.cmd)
    elif a.cmd == "convert":
        cmd_convert(a)
    elif a.cmd == "import-cr":
        cmd_import_cr(a)
    else:
        ap.print_help()
        sys.exit(1)


if __name__ == "__main__":
    guard(main)
