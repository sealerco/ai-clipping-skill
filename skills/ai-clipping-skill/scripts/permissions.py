#!/usr/bin/env python3
"""Creator permission records and takedowns: whose footage may be clipped, on what terms, and what to
do when a creator asks for clips to come down.

    python3 scripts/permissions.py --add <creator-id> --name "Creator Name" --granted-by "Who said yes" \\
        --role creator --basis permission --granted-at 2026-12-01 --platforms TIKTOK,YOUTUBE \\
        --proof https://link-to-the-written-yes [--expires 2027-06-01] [--sources https://twitch.tv/name] \\
        [--credit @handle] [--no-monetize] [--handle TWITCH=name] [--note "..."]
    python3 scripts/permissions.py --list                         # every creator and whether clips may go out
    python3 scripts/permissions.py --check <creator-id> [--platform TIKTOK]   # exit 0 when valid
    python3 scripts/permissions.py --takedown <creator-id> --from "Who asked" --reason "..." \\
        [--proof <link to the request>] [--received 2026-12-06T09:00] [--only <post url> ...] [--keep-permission]
    python3 scripts/permissions.py --removed <post url>           # after deleting a post in the app

The records live in one file for every campaign, like the ledger: ~/.ai-clipping/permissions.json
(AI_CLIPPING_HOME moves the folder, AI_CLIPPING_PERMISSIONS or --permissions names another file).

A record is one creator: their name, handles, and one or more grants. A grant says who granted the
rights (the creator, their manager, a brand running a paid campaign for them), the basis
("permission": a written yes from the creator or their team; "campaign": the creator's own paid
clipping campaign or bounty; "license": a license that covers this use; "public-domain"), the
scope (platforms, whether the clips may earn money, which channels or videos, the credit line they
want), the day it was given, when it ends, and a link to the proof (the email, the DM, the campaign
page, the license). A grant without a proof link isn't valid, except a credit-only one.

campaign.json names whose footage it is in footage.creator. campaign.py and check_clips.py block
every clip of a creator without a valid grant: no record, no proof, expired, revoked by a takedown,
a platform the grant doesn't cover, monetized clips when the grant says no money, or footage from a
channel outside the grant. A grant with a credit line makes that handle required in every caption.

A "credit-only" grant is for clipping without asking first: nobody granted it and it needs no proof,
but it needs the creator's handle (--credit) and channel link (--link), and every caption must hold
both. A copyright claim or takedown request then blocks the creator for good.

--takedown records a creator's request (or a platform's copyright claim) to take clips down. By
default it revokes every grant of that creator and blocks them permanently (no new --add is
accepted and no clip of theirs passes the checks again), lists every
post of theirs in the ledger and writes takedowns/<id>.md next to the permissions file: each link
to delete, the submissions to withdraw, and a reply to send once they are gone. --only limits it to
some posts, and --keep-permission keeps the grants (a creator who wants one clip gone, not all).
--removed marks a post as deleted; when the last one is, the takedown is closed. Nothing here
deletes a post itself: the user deletes each one in the app.

Exit code 0 on success, 1 on any refusal (with --check: when the creator has no valid grant).
"""
import argparse, datetime, os, re, sys

sys.dont_write_bytecode = True   # nothing is ever written into the skill's own folder
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cliplib import (LIMITS, PLATFORMS, die, guard, iso, ledger_path, links, load_ledger, mentions, now_utc,  # noqa: E402
                     parse_time, parse_user_time, post_key, read_json, reading, rel, remember_read, save_ledger,
                     sha256, user_home, valid_id, write_text)

BASES = {"permission": "written permission from the creator or their team",
         "campaign": "the creator's own paid clipping campaign or bounty",
         "license": "a license that covers this use",
         "public-domain": "public-domain footage",
         "credit-only": "no permission asked; every caption credits and links the creator, and a claim blocks them"}
TAKEDOWN_HOURS = 24   # the target for deleting every post after a takedown request
WHAT = "the permission records"


def permissions_path(override=None):
    """--permissions, else AI_CLIPPING_PERMISSIONS, else <user_home>/permissions.json."""
    p = override or os.environ.get("AI_CLIPPING_PERMISSIONS")
    return os.path.abspath(os.path.expanduser(p)) if p else os.path.join(user_home(), "permissions.json")


def load_permissions(path=None):
    """permissions.json: {"creators": {id: record}}. A damaged file is an error and is left as it is."""
    path = path or permissions_path()
    remember_read(path)
    if not os.path.exists(path):
        return {"creators": {}}
    data = read_json(path, WHAT)
    if not isinstance(data, dict) or not isinstance(data.get("creators", {}), dict) or not all(
            isinstance(v, dict) for v in data.get("creators", {}).values()):
        die(f"{WHAT} ({rel(path)}) are damaged: the file must hold \"creators\", one record per creator id. It was "
            "left as it is")
    data.setdefault("creators", {})
    reading(None)
    return data


def _day(v):
    if not isinstance(v, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", v.strip()):
        return None
    try:
        return datetime.date.fromisoformat(v.strip())
    except ValueError:
        return None


def _link(v):
    return isinstance(v, str) and re.match(r"(?i)^https?://\S+\.\S+", v.strip()) is not None


def _norm(u):
    u = re.sub(r"(?i)^https?://", "", (u or "").strip())
    u = re.sub(r"(?i)^(?:www|m)\.", "", u)
    return u.rstrip("/").lower()


def source_covered(src, allowed):
    """A campaign's footage source is inside one of the grant's sources: the same link, or a page under it
    (twitch.tv/name covers twitch.tv/name/videos/123, not twitch.tv/name2)."""
    s = _norm(src)
    for a in allowed:
        a = _norm(a)
        if a and (s == a or s.startswith(a + "/") or s.startswith(a + "?")):
            return True
    return False


def grant_problems(g):
    """What makes a grant unusable as written (missing fields), as short phrases."""
    out = []
    if not isinstance(g, dict):
        return ["a grant must be an object"]
    credit_only = g.get("basis") == "credit-only"
    gb = g.get("granted_by")
    if credit_only:
        pass   # nobody granted it: the credit and the link stand in for the yes
    elif not isinstance(gb, dict) or not isinstance(gb.get("name"), str) or not gb["name"].strip():
        out.append("who granted it (granted_by.name)")
    elif not isinstance(gb.get("role"), str) or not gb["role"].strip():
        out.append("their role (granted_by.role: creator, manager, brand...)")
    if g.get("basis") not in BASES:
        out.append(f"the basis ({', '.join(BASES)})")
    if _day(g.get("granted_at")) is None:
        out.append("the day it was granted (granted_at, YYYY-MM-DD)")
    if g.get("expires") is not None and _day(g.get("expires")) is None:
        out.append("an end day as YYYY-MM-DD (expires), or null")
    proof = g.get("proof")
    request_proof = (g.get("basis") == "campaign" and isinstance(proof, dict) and isinstance(proof.get("file"), str)
                     and os.path.isfile(proof["file"]))   # a bounty request the creator sent, kept by bounties.py
    if not credit_only and not request_proof and (not isinstance(proof, dict) or not _link(proof.get("link"))):
        out.append("a proof link (proof.link: the email, DM, campaign page or license, https://...)")
    sc = g.get("scope")
    if not isinstance(sc, dict):
        out.append("the scope (platforms, monetize, sources)")
    else:
        pl = sc.get("platforms")
        if not isinstance(pl, list) or not pl or not all(p in PLATFORMS for p in pl):
            out.append(f"the platforms it covers (scope.platforms, from {', '.join(PLATFORMS)})")
        if not isinstance(sc.get("monetize"), bool):
            out.append("whether the clips may earn money (scope.monetize true or false)")
        if sc.get("sources") is not None and (not isinstance(sc["sources"], list) or not all(
                isinstance(x, str) and x.strip() for x in sc["sources"])):
            out.append("scope.sources as a list of channel or video links (empty for all of their content)")
        cr = sc.get("credit")
        if cr is not None and not (isinstance(cr, str) and mentions(cr) == [cr.strip()]):
            out.append("scope.credit as one handle like @name, or null")
        lk = sc.get("link")
        if lk is not None and not _link(lk):
            out.append("scope.link as the creator's channel or profile link (https://...), or null")
        if credit_only:
            if not (isinstance(cr, str) and cr.strip()):
                out.append("the creator's handle to credit in every caption (scope.credit)")
            if not _link(lk):
                out.append("the link to the creator's channel to put in every caption (scope.link)")
    return out


def _revoked_after(g, rec):
    """True when a takedown revoked the creator's grants after this grant was given."""
    rv = rec.get("revoked")
    if not isinstance(rv, dict):
        return False
    at = parse_time(rv.get("at"))
    if at is None:
        return True
    rec_at = parse_time(g.get("recorded_at")) if isinstance(g, dict) else None
    if rec_at is not None:
        return rec_at <= at
    day = _day(g.get("granted_at")) if isinstance(g, dict) else None
    return day is None or day <= at.date()


def blocked(rec):
    """The block a takedown put on this creator, or None. A block is permanent: no grant counts after it."""
    b = rec.get("blocked") if isinstance(rec, dict) else None
    return b if isinstance(b, dict) else None


def grant_state(g, rec, today):
    """(usable, why not) for one grant on a given day, before scope is compared."""
    b = blocked(rec)
    if b:
        return False, (f"blocked for good after a takedown on {str(b.get('at'))[:10]} ({b.get('reason')}); never "
                       "clip this creator again")
    probs = grant_problems(g)
    if probs:
        return False, "the grant is missing " + "; ".join(probs)
    if _revoked_after(g, rec):
        return False, f"revoked by a takedown on {str(rec['revoked'].get('at'))[:10]}"
    if _day(g["granted_at"]) > today:
        return False, f"granted from {g['granted_at']}, which hasn't come yet"
    if g.get("expires") and _day(g["expires"]) < today:
        return False, f"expired on {g['expires']}"
    return True, ""


def valid_grants(rec, today, platform=None, monetize=True, sources=None):
    """(grants that cover this use, reasons the others don't)."""
    good, why = [], []
    b = blocked(rec)
    if b:
        return [], [f"blocked for good after a takedown on {str(b.get('at'))[:10]} ({b.get('reason')}); never clip "
                    "this creator again"]
    grants = rec.get("grants") if isinstance(rec.get("grants"), list) else []
    if not grants:
        return [], ["no grant is recorded"]
    for n, g in enumerate(grants, 1):
        label = f"grant {g.get('id') or n}" if isinstance(g, dict) else f"grant {n}"
        usable, reason = grant_state(g, rec, today)
        if not usable:
            why.append(f"{label}: {reason}")
            continue
        sc = g["scope"]
        if platform and platform not in sc["platforms"]:
            why.append(f"{label}: covers {', '.join(LIMITS[p]['label'] for p in sc['platforms'])}, not "
                       f"{LIMITS[platform]['label']}")
            continue
        if monetize and sc["monetize"] is not True:
            why.append(f"{label}: the clips may not earn money, and these do (campaign payouts or ad revenue)")
            continue
        allowed = sc.get("sources") or []
        if allowed:
            if sources is not None and not sources:
                why.append(f"{label}: covers only {', '.join(allowed)}; say where the footage comes from in "
                           "footage.sources")
                continue
            outside = [s for s in (sources or []) if not source_covered(s, allowed)]
            if outside:
                why.append(f"{label}: covers only {', '.join(allowed)}, not {', '.join(outside)}")
                continue
        good.append(g)
    return good, why


def creators_of(footage):
    """The creator ids a campaign's footage names: footage.creator as one id, or {source file: id}."""
    cr = footage.get("creator") if isinstance(footage, dict) else None
    if isinstance(cr, str):
        return [cr] if cr.strip() else []
    if isinstance(cr, dict):
        return sorted({v for v in cr.values() if isinstance(v, str) and v.strip()})
    return []


def creator_for(footage, src_file):
    """The creator id of one source file, or None."""
    cr = footage.get("creator") if isinstance(footage, dict) else None
    if isinstance(cr, str) and cr.strip():
        return cr
    if isinstance(cr, dict) and src_file:
        base = os.path.basename(str(src_file)).casefold()
        for k, v in cr.items():
            if os.path.basename(str(k)).casefold() == base and isinstance(v, str):
                return v
    return None


def check_creator_field(c):
    """Shape problems of footage.creator: [(field, message)]."""
    ft = c.get("footage") if isinstance(c.get("footage"), dict) else {}
    cr = ft.get("creator")
    own = c.get("own_content") is True
    if cr is None:
        if own:
            return []
        return [("footage.creator", "whose footage this is: the id of their permission record (permissions.py "
                 "--list shows them; permissions.py --add records a new one with who granted the rights and the proof "
                 "link). Clips of a creator without a valid record are blocked")]
    if isinstance(cr, str):
        return [] if valid_id(cr) else [("footage.creator", "a creator id: lowercase letters, digits and dashes")]
    if isinstance(cr, dict) and cr and all(isinstance(k, str) and valid_id(v) for k, v in cr.items()):
        files = ft.get("files") if isinstance(ft.get("files"), list) else []
        missing = [f for f in files if isinstance(f, str) and creator_for(ft, f) is None]
        if missing:
            return [("footage.creator", f"say whose footage {', '.join(missing)} is (each supplied file needs a creator)")]
        return []
    return [("footage.creator", "one creator id (\"creator-name\"), or {\"<source file>\": \"<creator id>\"} when "
             "the footage comes from several creators")]


def campaign_rights(c, reg=None, today=None):
    """(issues as (level, field, message), one summary per creator for the checklist)."""
    if not isinstance(c, dict) or c.get("own_content") is True:
        return [], []
    ft = c.get("footage") if isinstance(c.get("footage"), dict) else {}
    ids = creators_of(ft)
    if not ids:
        return [], []
    reg = reg if reg is not None else load_permissions()
    today = today or now_utc().date()
    plats = [p for p in (c.get("platforms") or {}) if p in PLATFORMS] if isinstance(c.get("platforms"), dict) else []
    sources = ft.get("sources") if isinstance(ft.get("sources"), list) else []
    issues, summary = [], []
    for cid in ids:
        rec = reg["creators"].get(cid)
        if not isinstance(rec, dict):
            issues.append(("error", "footage.creator", f"no permission record for {cid}. Clips of a creator are blocked "
                           "until one is recorded: permissions.py --add " + cid + " with who granted the rights, the "
                           "scope, the day and the proof link"))
            continue
        name = rec.get("name") or cid
        good, why = valid_grants(rec, today, None, True, sources)
        if not good:
            issues.append(("error", "footage.creator", f"{name} ({cid}) has no valid permission for this campaign: "
                           + "; ".join(why) + ". Their clips are blocked"))
            continue
        covered = sorted({p for g in good for p in g["scope"]["platforms"]})
        missing = [p for p in plats if p not in covered]
        if missing:
            issues.append(("warning", "footage.creator", f"{name}'s permission doesn't cover "
                           f"{', '.join(LIMITS[p]['label'] for p in missing)}: clips there are blocked"))
        g = good[-1]
        summary.append({"id": cid, "name": name, "grant": g, "platforms": covered, "missing": missing})
    return issues, summary


def post_rights(c, footage, src_file, platform, caption, reg=None, today=None):
    """(creator id or None, [(level, message)]) for one post of a campaign."""
    if not isinstance(c, dict) or c.get("own_content") is True:
        return None, []
    cid = creator_for(footage, src_file)
    if not cid:
        return None, [("error", "this clip's footage names no creator (footage.creator), so there is no permission "
                       "record behind it. Clips are blocked until one is named and recorded")]
    reg = reg if reg is not None else load_permissions()
    today = today or now_utc().date()
    rec = reg["creators"].get(cid)
    if not isinstance(rec, dict):
        return cid, [("error", f"no permission record for {cid}: blocked. Record who granted the rights with "
                      f"permissions.py --add {cid}")]
    sources = footage.get("sources") if isinstance(footage.get("sources"), list) else []
    good, why = valid_grants(rec, today, platform, True, sources)
    if not good:
        return cid, [("error", f"no valid permission from {rec.get('name') or cid} for this clip: " + "; ".join(why))]
    out = []
    name = rec.get("name") or cid
    credits = sorted({g["scope"]["credit"].strip() for g in good if isinstance(g["scope"].get("credit"), str)})
    have = {m.lower() for m in mentions(caption or "")}
    if credits and not any(cr.lower() in have for cr in credits):
        out.append(("error", f"credit {name}: tag {credits[0]} in the caption"))
    want = sorted({g["scope"]["link"].strip() for g in good if isinstance(g["scope"].get("link"), str)})
    if want and not any(link_in(caption, w) for w in want):
        out.append(("error", f"link to {name}'s channel: put {want[0]} in the caption"))
    return cid, out


def link_in(text, want):
    """The creator's link is in the text: the same link, or a page under it."""
    w = _norm(want)
    return any(_norm(x) == w or _norm(x).startswith(w + "/") for x in links(text or ""))


def rights_line(summary):
    """The checklist line for the rights behind the footage."""
    bits = []
    for s in summary:
        g = s["grant"]
        gb = g.get("granted_by") or {}
        who = (f", granted by {gb['name']} ({gb.get('role')})" if isinstance(gb.get("name"), str) and gb["name"].strip()
               else "")
        t = (f"{s['name']} (`{s['id']}`): {BASES[g['basis']]}{who}, recorded on "
             f"{g['granted_at']}" + (f", until {g['expires']}" if g.get("expires") else ", no end date")
             + f"; covers {', '.join(LIMITS[p]['label'] for p in s['platforms'])}"
             + (f"; only {', '.join(g['scope']['sources'])}" if g["scope"].get("sources") else "")
             + (f"; credit {g['scope']['credit']} in every caption" if g["scope"].get("credit") else "")
             + (f"; link {g['scope']['link']} in every caption" if g["scope"].get("link") else "")
             + (f"; proof: {g['proof']['link']}" if _link((g.get("proof") or {}).get("link")) else "")
             + (f"; doesn't cover {', '.join(LIMITS[p]['label'] for p in s['missing'])}, so clips there are blocked"
                if s.get("missing") else ""))
        bits.append(t)
    return "**Rights:** " + " | ".join(bits) + "."


# ---- the command line

def add(path, cid, a):
    if not valid_id(cid):
        die("the creator id is lowercase letters, digits and dashes, like \"some-streamer\"")
    reg = load_permissions(path)
    b = blocked(reg["creators"].get(cid))
    if b:
        die(f"{cid} is blocked for good since a takedown on {str(b.get('at'))[:10]} ({b.get('reason')}). Their "
            "material is never used again")
    if a.basis == "credit-only" and not a.granted_at:
        a.granted_at = now_utc().date().isoformat()
    plats = [p.strip().upper() for p in (a.platforms or "").split(",") if p.strip()]
    srcs = [s.strip() for s in (a.sources or "").split(",") if s.strip()]
    grant = {"basis": a.basis, "granted_by": {"name": (a.granted_by or "").strip(), "role": (a.role or "").strip()},
             "granted_at": (a.granted_at or "").strip(), "expires": a.expires,
             "scope": {"platforms": plats, "monetize": not a.no_monetize, "sources": srcs,
                       "credit": a.credit.strip() if a.credit else None, "link": a.link.strip() if a.link else None},
             "proof": {"link": (a.proof or "").strip()}, "recorded_at": iso(now_utc())}
    if a.basis == "credit-only":
        grant.pop("granted_by")
        if not grant["proof"]["link"]:
            grant.pop("proof")
    elif a.contact:
        grant["granted_by"]["contact"] = a.contact.strip()
    if a.proof_file and "proof" in grant:
        if not os.path.isfile(a.proof_file):
            die(f"--proof-file {a.proof_file} not found")
        grant["proof"]["file"] = os.path.abspath(a.proof_file)
        grant["proof"]["sha256"] = sha256(a.proof_file)
    if a.note:
        grant["note"] = a.note.strip()
    probs = grant_problems(grant)
    if probs:
        die("this grant is missing " + "; ".join(probs))
    if a.expires and _day(a.expires) < _day(grant["granted_at"]):
        die("--expires is before --granted-at")
    rec = reg["creators"].setdefault(cid, {"name": a.name or cid, "handles": {}, "grants": [], "takedowns": []})
    if a.name:
        rec["name"] = a.name.strip()
    for h in a.handle or []:
        if "=" not in h:
            die("--handle is PLATFORM=handle, like TWITCH=somestreamer")
        k, v = h.split("=", 1)
        rec.setdefault("handles", {})[k.strip().upper()] = v.strip()
    rec.setdefault("grants", [])
    grant["id"] = f"g{len(rec['grants']) + 1}"
    rec["grants"].append(grant)
    save_ledger(path, reg, WHAT)
    who = f", granted by {grant['granted_by']['name']}" if "granted_by" in grant else ""
    print(f"recorded: {rec['name']} ({cid}) grant {grant['id']}, {BASES[a.basis]}{who}, on {grant['granted_at']} "
          f"for {', '.join(plats)} -> {rel(path)}")
    if rec.get("revoked"):
        print(f"note: {cid} was revoked by a takedown on {str(rec['revoked'].get('at'))[:10]}; this new grant is "
              "recorded after it, so it is valid. Keep the proof that they agreed again")
    print("next: put \"creator\": \"" + cid + "\" under footage in campaign.json and run campaign.py")


def status_text(rec, today):
    good, why = valid_grants(rec, today, None, False, None)
    if good:
        g = good[-1]
        return "valid: " + ", ".join(g["scope"]["platforms"]) + (f" until {g['expires']}" if g.get("expires") else "")
    return "BLOCKED: " + "; ".join(why)


def show(path):
    reg = load_permissions(path)
    today = now_utc().date()
    if not reg["creators"]:
        print(f"no permission records yet ({rel(path)}). Record one with --add")
        return
    for cid, rec in sorted(reg["creators"].items()):
        print(f"{cid}  {rec.get('name') or ''}  {status_text(rec, today)}")
        for g in rec.get("grants") or []:
            if isinstance(g, dict):
                gb = g.get("granted_by") or {}
                print(f"  {g.get('id')}: {g.get('basis')} from {gb.get('name')} ({gb.get('role')}) on {g.get('granted_at')}"
                      f", proof {(g.get('proof') or {}).get('link')}")
        for t in rec.get("takedowns") or []:
            left = [p for p in t.get("posts") or [] if not p.get("removed_at")]
            print(f"  takedown {t.get('id')} from {t.get('from')} on {str(t.get('received_at'))[:16]}: {t.get('status')}"
                  + (f", {len(left)} post(s) still up" if left else ""))


def check(path, cid, platform):
    reg = load_permissions(path)
    rec = reg["creators"].get(cid)
    if not isinstance(rec, dict):
        print(f"{cid}: no permission record. Clips are blocked")
        sys.exit(1)
    if platform and platform not in PLATFORMS:
        die(f"--platform is one of {', '.join(PLATFORMS)}")
    good, why = valid_grants(rec, now_utc().date(), platform, True, None)
    if good:
        print(f"{cid}: valid ({status_text(rec, now_utc().date())})")
        return
    print(f"{cid}: BLOCKED: " + "; ".join(why))
    sys.exit(1)


def takedown_page(rec, cid, t, subs, deadline):
    lines = [f"# Takedown: {rec.get('name') or cid}", "",
             f"Request from **{t['from']}**, received {t['received_at']}. Reason: {t['reason']}."
             + (f" Request: {t['proof']}" if t.get("proof") else ""), ""]
    if t["revokes"]:
        lines += [f"{rec.get('name') or cid} is blocked for good: every grant is revoked, no new grant can be "
                  "recorded, and no clip of their material passes the checks again.", ""]
    else:
        lines += ["Only the posts below come down. The permission itself stands.", ""]
    lines += [f"## 1. Delete each post (by {deadline})", ""]
    if not t["posts"]:
        lines += ["No post of theirs is in the ledger. Check each account by hand for clips of them that went out "
                  "before the ledger, and delete those.", ""]
    for p in t["posts"]:
        lines.append(f"- [ ] {LIMITS.get(p.get('platform'), {}).get('label', p.get('platform'))} on {p.get('account')}: "
                     + (p.get("url") or "(no link recorded: find it in the app)")
                     + f" (campaign {p.get('campaign')}). Delete it in the app, then run "
                     f"`permissions.py --removed {p.get('url') or '<link>'}`")
    lines.append("")
    lines += ["Delete the post; making it private or archiving it is not enough on every platform. Don't post the "
              "clip again anywhere, and don't edit it into a new one.", ""]
    lines += ["## 2. Withdraw from campaigns", ""]
    if subs:
        lines += [f"- [ ] {s['url']} was submitted to {s['campaign']}" + (f" (submission {s['submission_id']})"
                  if s.get("submission_id") else "") + ": withdraw it there, or tell the campaign team it was taken "
                  "down at the creator's request" for s in subs]
    else:
        lines.append("- Nothing was submitted.")
    lines += ["", "## 3. Reply once every post is gone", "",
              "> Hi " + str(t["from"]).split()[0] + ", thanks for letting us know. We have removed "
              + (f"all {len(t['posts'])} clip(s)" if t["posts"] else "the clips") + f" of {rec.get('name') or cid}"
              + (" and won't use your material again." if t["revokes"] else ".")
              + " Sorry for the trouble.", "",
              "If the request came through a platform (a copyright notice on TikTok, Instagram or YouTube), the "
              "platform may already have removed the post and may count a strike against the account. Don't "
              "repost it. If you think the notice is wrong, read the platform's counter-notice rules first; that is a "
              "legal statement.", ""]
    return "\n".join(lines)


def takedown(path, lpath, cid, a):
    if not valid_id(cid):
        die("the creator id is lowercase letters, digits and dashes")
    if not a.sender or not a.reason:
        die("--takedown needs --from (who asked) and --reason (what they said, in short)")
    reg = load_permissions(path)
    ledger = load_ledger(lpath)
    now = now_utc()
    received = now
    if a.received:
        t, _, problem = parse_user_time(a.received, None)
        if problem:
            die(f"--received: {problem}")
        received = t
    rec = reg["creators"].setdefault(cid, {"name": cid, "handles": {}, "grants": [], "takedowns": []})
    only = {post_key(u) for u in a.only or []}
    posts = []
    for k, e in ledger["posts"].items():
        mine = bool(e.get("url")) and post_key(e["url"]) in only if only else e.get("creator") == cid
        if not mine:
            continue
        if e.get("removed_at"):
            continue
        posts.append({"key": k, "url": e.get("url"), "platform": e.get("platform"), "account": e.get("account"),
                      "campaign": e.get("campaign"), "removed_at": None})
    missing = only - {post_key(p["url"]) for p in posts if p.get("url")}
    if missing:
        die(f"{len(missing)} link(s) given with --only aren't in the ledger as live posts. Check the links")
    tid = f"{cid}-{received:%Y%m%d-%H%M}"
    revokes = not a.keep_permission
    t = {"id": tid, "received_at": iso(received), "from": a.sender.strip(), "reason": a.reason.strip(),
         "proof": a.proof, "revokes": revokes, "posts": posts, "status": "open" if posts else "done", "recorded": iso(now)}
    rec.setdefault("takedowns", []).append(t)
    if revokes:
        rec["revoked"] = {"at": iso(now), "takedown": tid, "reason": t["reason"]}
        rec["blocked"] = {"at": iso(now), "takedown": tid, "reason": t["reason"]}
    for p in posts:
        ledger["posts"][p["key"]]["takedown"] = tid
    keys = {p["key"] for p in posts}
    urls = {post_key(ledger["posts"][k]["url"]) for k in keys if ledger["posts"][k].get("url")}
    subs = [s for s in ledger["submissions"] if post_key(s.get("url")) in urls]
    deadline = f"{(received + datetime.timedelta(hours=TAKEDOWN_HOURS)):%Y-%m-%d %H:%M} UTC"
    page = os.path.join(os.path.dirname(path), "takedowns", f"{tid}.md")
    write_text(page, takedown_page(rec, cid, t, subs, deadline))
    save_ledger(path, reg, WHAT)
    if posts:
        save_ledger(lpath, ledger)
    print(f"takedown {tid} recorded" + (f"; {cid} is blocked for good (every permission revoked)" if revokes else "")
          + f". {len(posts)} post(s) to delete by {deadline}, {len(subs)} submission(s) to withdraw -> {rel(page)}")
    for p in posts:
        print(f"  delete: {p['url'] or '(no link recorded)'} ({p['account']}, {p['campaign']})")
    if not posts:
        print("no post of theirs is in the ledger. Check each account by hand for older clips of them")
    print("next: show the takedown page to the user. They delete each post in the app; then permissions.py --removed "
          "<link> for each")


def removed(path, lpath, url):
    reg = load_permissions(path)
    ledger = load_ledger(lpath)
    k = post_key(url)
    now = iso(now_utc())
    for cid, rec in reg["creators"].items():
        for t in rec.get("takedowns") or []:
            for p in t.get("posts") or []:
                if p.get("url") and post_key(p["url"]) == k:
                    if p.get("removed_at"):
                        die(f"{url} is already marked as removed ({p['removed_at']})")
                    p["removed_at"] = now
                    if p["key"] in ledger["posts"]:
                        ledger["posts"][p["key"]]["removed_at"] = now
                    left = [x for x in t["posts"] if not x.get("removed_at")]
                    if not left:
                        t["status"] = "done"
                    save_ledger(path, reg, WHAT)
                    save_ledger(lpath, ledger)
                    print(f"removed: {url} (takedown {t['id']})")
                    print(f"{len(left)} post(s) still up for this takedown" if left else
                          f"takedown {t['id']} is done: every post is gone. Send the reply on its page")
                    return
    die(f"{url} isn't part of an open takedown. Record the request first with --takedown <creator-id>")


def main():
    ap = argparse.ArgumentParser(description="Creator permission records and takedowns.")
    ap.add_argument("--permissions", help="the permissions file (default: AI_CLIPPING_PERMISSIONS, else "
                    "~/.ai-clipping/permissions.json)")
    ap.add_argument("--ledger", help="the ledger file (default: AI_CLIPPING_LEDGER, else ~/.ai-clipping/ledger.json)")
    ap.add_argument("--add", metavar="CREATOR_ID")
    ap.add_argument("--name", help="with --add: the creator's name as they go by")
    ap.add_argument("--handle", action="append", help="with --add: PLATFORM=handle (repeat)")
    ap.add_argument("--granted-by", help="with --add: who granted the rights")
    ap.add_argument("--role", help="with --add: their role (creator, manager, agency, brand, rights holder)")
    ap.add_argument("--contact", help="with --add: how to reach them (kept in the record)")
    ap.add_argument("--basis", choices=sorted(BASES), help="with --add: what the rights rest on")
    ap.add_argument("--granted-at", help="with --add: the day they said yes, YYYY-MM-DD")
    ap.add_argument("--expires", help="with --add: the last day it holds, YYYY-MM-DD")
    ap.add_argument("--platforms", help="with --add: the platforms it covers, like TIKTOK,INSTAGRAM,YOUTUBE")
    ap.add_argument("--sources", help="with --add: only these channels or videos (comma-separated links)")
    ap.add_argument("--credit", help="with --add: the handle every caption must tag")
    ap.add_argument("--link", help="with --add: the creator's channel link every caption must hold (required for "
                    "credit-only)")
    ap.add_argument("--no-monetize", action="store_true", help="with --add: the clips may not earn money")
    ap.add_argument("--proof", help="with --add or --takedown: the link to the written yes, or to the request")
    ap.add_argument("--proof-file", help="with --add: a saved copy of the proof (its fingerprint is kept)")
    ap.add_argument("--note", help="with --add: anything else they said")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--check", metavar="CREATOR_ID")
    ap.add_argument("--platform", help="with --check: one platform")
    ap.add_argument("--takedown", metavar="CREATOR_ID")
    ap.add_argument("--from", dest="sender", help="with --takedown: who asked")
    ap.add_argument("--reason", help="with --takedown: what they asked, in short")
    ap.add_argument("--received", help="with --takedown: when it came in (default now)")
    ap.add_argument("--only", action="append", metavar="POST_URL", help="with --takedown: only this post (repeat)")
    ap.add_argument("--keep-permission", action="store_true", help="with --takedown: the grants stay valid")
    ap.add_argument("--removed", metavar="POST_URL")
    a = ap.parse_args()
    path = permissions_path(a.permissions)
    lpath = ledger_path(a.ledger)
    if a.add:
        add(path, a.add, a)
    elif a.list:
        show(path)
    elif a.check:
        check(path, a.check, (a.platform or "").strip().upper() or None)
    elif a.takedown:
        takedown(path, lpath, a.takedown, a)
    elif a.removed:
        removed(path, lpath, a.removed)
    else:
        die("say what to do: --add <creator-id> ..., --list, --check <creator-id>, --takedown <creator-id> ... or "
            "--removed <post url>")


if __name__ == "__main__":
    guard(main)
