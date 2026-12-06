#!/usr/bin/env python3
"""Find new VODs from creators who gave permission to be clipped, and queue them for the pipeline.

    python3 scripts/discover.py --check                  # the creators file: who is active, who isn't and why
    python3 scripts/discover.py --poll                   # fetch new VODs of every active creator into the queue
    python3 scripts/discover.py --poll --saved replies/  # the same from saved API replies (no network)
    python3 scripts/discover.py --list                   # the queue
    python3 scripts/discover.py --take <item> --into <campaign folder> [--download]
    python3 scripts/discover.py --skip <item>

Only creators with a valid grant are polled: a `permission` block in the creators file, or a
grant in permissions.json under the same id (references/permissions.md), credit-only included. A
takedown recorded in permissions.json blocks the creator for good. The creators file
(<home>/creators.json, or --creators) lists each one: platform, channel, and a `permission` block
with who granted it, when, the proof (a file next to creators.json or a link) and, when it ends,
`expires`. A creator without proof, with an expired or revoked permission, or whose permission
doesn't cover VODs, is never polled, and items already queued for them are blocked. Permission is
checked again at --take, so a creator who withdraws it between the poll and the cut is respected.

Twitch: the Helix API (GET /helix/users, GET /helix/videos?type=archive), with an app token from
TWITCH_CLIENT_ID and TWITCH_CLIENT_SECRET (or TWITCH_APP_TOKEN with TWITCH_CLIENT_ID). Past
broadcasts only, unless the creator's scope adds "highlights" or "uploads".
YouTube: the channel's public feed (youtube.com/feeds/videos.xml?channel_id=UC...), no key needed;
it holds the channel's 15 newest videos. Shorts are left out: they are clips already.

A VOD waits `settle_minutes` (default 30) after its broadcast ends before it is ready, so a stream
still live or still processing is never cut half-way. Items older than the creator's
`max_age_days` (default 14) or published before the permission was granted are left out.

--take prints the yt-dlp command that saves the VOD into the campaign folder (or runs it with
--download when yt-dlp is installed), and adds the file, its recording date and its link to that
folder's campaign.json under `footage`, so check_clips.py accepts it as the campaign's footage.

The queue lives next to the creators file (<home>/discovery-queue.json). <home> is
AI_CLIPPING_HOME, else ~/.ai-clipping. CLIP_NOW fixes the clock for tests.
"""
import argparse, datetime, json, os, re, shutil, subprocess, sys, urllib.error, urllib.parse, urllib.request
import xml.etree.ElementTree as ET

sys.dont_write_bytecode = True   # nothing is ever written into the skill's own folder
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cliplib import die, guard, iso, now_utc, parse_time, read_json, rel, user_home, valid_id, write_json  # noqa: E402

PLATFORMS = ("TWITCH", "YOUTUBE")
SCOPES = ("vods", "highlights", "uploads")
DEFAULT_SETTLE_MIN = 30
DEFAULT_MAX_AGE_DAYS = 14
TWITCH_TYPES = {"archive": "vods", "highlight": "highlights", "upload": "uploads"}
YT_FEED = "https://www.youtube.com/feeds/videos.xml?channel_id="
NS = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015",
      "media": "http://search.yahoo.com/mrss/"}
STATUSES = ("waiting", "ready", "taken", "skipped", "blocked")


# ---- the creators file

def creators_path(override=None):
    return os.path.abspath(os.path.expanduser(override)) if override else os.path.join(user_home(), "creators.json")


def queue_path(creators_file):
    return os.path.join(os.path.dirname(creators_file), "discovery-queue.json")


def day(text):
    if not isinstance(text, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return None
    try:
        return datetime.date.fromisoformat(text)
    except ValueError:
        return None


_REGISTRY = []


def registry_record(cid):
    """The creator's record in permissions.json (references/permissions.md), or None."""
    import permissions as pm
    if not _REGISTRY:
        _REGISTRY.append(pm.load_permissions())
    rec = _REGISTRY[0]["creators"].get(cid)
    return rec if isinstance(rec, dict) else None


def registry_problem(c, today):
    """None when permissions.json holds a grant that covers this creator today (credit-only included), and
    then `c["permission"]` is filled from it; else why not. A takedown there blocks the creator for good,
    whatever the creators file says."""
    import permissions as pm
    rec = registry_record(c["id"])
    if rec is None:
        return "no permission on file: add a `permission` block with who granted it, when, and the proof, or " \
               "record them with permissions.py --add (credit-only needs --credit and --link)"
    good, why = pm.valid_grants(rec, today, None, True, None)
    if not good:
        return "permissions.json: " + "; ".join(why)
    sc = c.get("scope", ["vods"])
    if not isinstance(sc, list) or not sc or any(x not in SCOPES for x in sc):
        return "scope must be a list from: " + ", ".join(SCOPES)
    g = good[-1]
    who = (g.get("granted_by") or {}).get("name") or "nobody (credit-only: credit " + str(g["scope"].get("credit")) + \
        " and link " + str(g["scope"].get("link")) + " in every caption)"
    c["permission"] = {"granted_by": who, "granted_at": g["granted_at"], "expires": g.get("expires"),
                       "evidence": (g.get("proof") or {}).get("link") or (g.get("proof") or {}).get("file") or g["basis"],
                       "basis": g["basis"], "scope": c.get("scope") or ["vods"], "from_registry": True}
    return None


def permission_problem(c, base_dir, today):
    """Why this creator may not be clipped today, or None when the permission holds. A `permission` block in
    the creators file, else a grant in permissions.json, counts; a takedown in permissions.json always wins."""
    import permissions as pm
    rec = registry_record(c["id"])
    b = pm.blocked(rec)
    if b:
        return (f"blocked for good after a takedown on {str(b.get('at'))[:10]} ({b.get('reason')}); never clip this "
                "creator again")
    p = c.get("permission")
    if not isinstance(p, dict) or p.get("from_registry"):
        return registry_problem(c, today)
    if p.get("revoked"):
        return "permission revoked" + (f" on {p['revoked']}" if isinstance(p["revoked"], str) else "")
    if not (isinstance(p.get("granted_by"), str) and p["granted_by"].strip()):
        return "permission.granted_by is empty: who said yes (the creator or their manager, by name)"
    granted = day(p.get("granted_at"))
    if not granted:
        return "permission.granted_at must be the day it was given, as YYYY-MM-DD"
    if granted > today:
        return f"permission.granted_at {granted} is in the future"
    ev = p.get("evidence")
    if not (isinstance(ev, str) and ev.strip()):
        return "permission.evidence is empty: a saved message, email or form (file next to creators.json) or a link to it"
    if not re.match(r"(?i)https?://", ev) and not os.path.isfile(os.path.join(base_dir, ev)):
        return f"permission.evidence {ev} isn't a file next to creators.json or a link"
    if p.get("expires") is not None:
        exp = day(p.get("expires"))
        if not exp:
            return "permission.expires must be YYYY-MM-DD or null"
        if exp < today:
            return f"permission expired on {exp}"
    scope = p.get("scope", ["vods"])
    if not isinstance(scope, list) or not scope or any(s not in SCOPES for s in scope):
        return "permission.scope must be a list from: " + ", ".join(SCOPES)
    return None


def creator_problem(c):
    if not isinstance(c, dict):
        return "each creator must be an object"
    if not valid_id(c.get("id")):
        return "id must be lowercase letters, digits and single dashes"
    if c.get("platform") not in PLATFORMS:
        return "platform must be TWITCH or YOUTUBE"
    ch = c.get("channel")
    if not isinstance(ch, str) or not ch.strip():
        return "channel is empty"
    if c["platform"] == "TWITCH" and not re.fullmatch(r"[A-Za-z0-9_]{3,25}", ch):
        return "channel must be the Twitch login (the name in twitch.tv/<login>)"
    if c["platform"] == "YOUTUBE" and not re.fullmatch(r"UC[A-Za-z0-9_-]{22}", ch):
        return "channel must be the YouTube channel id (UC followed by 22 characters), not the @handle"
    for k, lo in (("settle_minutes", 0), ("max_age_days", 1)):
        v = c.get(k)
        if v is not None and (isinstance(v, bool) or not isinstance(v, int) or v < lo):
            return f"{k} must be a whole number of at least {lo}"
    return None


def load_creators(path):
    data = read_json(path, "the creators who gave permission to be clipped")
    items = data.get("creators") if isinstance(data, dict) else None
    if not isinstance(items, list):
        die(f"{rel(path)} must be {{\"creators\": [...]}}")
    seen, out = set(), []
    for i, c in enumerate(items):
        prob = creator_problem(c)
        if prob:
            die(f"{rel(path)}: creator {i + 1}{' (' + str(c.get('id')) + ')' if isinstance(c, dict) else ''}: {prob}")
        if c["id"] in seen:
            die(f"{rel(path)}: creator id {c['id']} appears twice")
        seen.add(c["id"])
        out.append(c)
    return out


def split_creators(creators, path):
    today = now_utc().date()
    base = os.path.dirname(path)
    active, refused = [], []
    for c in creators:
        prob = permission_problem(c, base, today)
        (refused if prob else active).append((c, prob))
    return active, refused


# ---- fetching

def http(url, headers=None, data=None):
    req = urllib.request.Request(url, headers=dict(headers or {}, **{"User-Agent": "ai-clipping-skill discover"}),
                                 data=data)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"{urllib.parse.urlsplit(url).netloc} answered {e.code}")
    except (urllib.error.URLError, OSError) as e:
        raise RuntimeError(f"can't reach {urllib.parse.urlsplit(url).netloc}: {getattr(e, 'reason', e)}")


class Twitch:
    def __init__(self):
        self.cid = os.environ.get("TWITCH_CLIENT_ID")
        self.token = os.environ.get("TWITCH_APP_TOKEN")
        self.secret = os.environ.get("TWITCH_CLIENT_SECRET")

    def headers(self):
        if not self.cid or not (self.token or self.secret):
            raise RuntimeError("set TWITCH_CLIENT_ID and TWITCH_CLIENT_SECRET (a free app at dev.twitch.tv/console)")
        if not self.token:
            body = urllib.parse.urlencode({"client_id": self.cid, "client_secret": self.secret,
                                           "grant_type": "client_credentials"}).encode()
            self.token = json.loads(http("https://id.twitch.tv/oauth2/token", data=body))["access_token"]
        return {"Client-Id": self.cid, "Authorization": "Bearer " + self.token}

    def videos(self, login):
        h = self.headers()
        users = json.loads(http("https://api.twitch.tv/helix/users?login=" + urllib.parse.quote(login), h))
        if not users.get("data"):
            raise RuntimeError(f"no Twitch user {login}")
        uid = users["data"][0]["id"]
        return json.loads(http(f"https://api.twitch.tv/helix/videos?user_id={uid}&type=all&first=50", h))


def twitch_duration(text):
    m = re.fullmatch(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?", text or "")
    if not m or not text:
        return None
    h, mi, s = (int(x or 0) for x in m.groups())
    return h * 3600 + mi * 60 + s


def twitch_items(reply, c):
    scope = c["permission"].get("scope", ["vods"])
    out = []
    for v in (reply or {}).get("data", []):
        kind = TWITCH_TYPES.get(v.get("type"))
        if kind not in scope:
            continue
        start = parse_time(v.get("created_at"))
        if not start or not v.get("id"):
            continue
        dur = twitch_duration(v.get("duration"))
        out.append({"video_id": str(v["id"]), "title": v.get("title") or "", "url": f"https://www.twitch.tv/videos/{v['id']}",
                    "started_at": start, "duration_s": dur, "kind": kind,
                    "live": bool(v.get("stream_id")) and dur is not None and
                    start + datetime.timedelta(seconds=dur) > now_utc() - datetime.timedelta(minutes=10)})
    return out


def youtube_items(xml_bytes, c):
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as e:
        raise RuntimeError(f"the YouTube feed isn't valid XML: {e}")
    out = []
    for e in root.findall("a:entry", NS):
        vid = e.findtext("yt:videoId", namespaces=NS)
        link = (e.find("a:link", NS).get("href") if e.find("a:link", NS) is not None else "") or ""
        start = parse_time(e.findtext("a:published", namespaces=NS))
        if not vid or not start or "/shorts/" in link:
            continue
        out.append({"video_id": vid, "title": e.findtext("a:title", default="", namespaces=NS),
                    "url": f"https://www.youtube.com/watch?v={vid}", "started_at": start, "duration_s": None,
                    "kind": "vods", "live": False})
    return out


def fetch(c, saved, twitch):
    """The creator's newest videos, from the network or from a saved reply in `saved`."""
    if c["platform"] == "TWITCH":
        if saved:
            p = os.path.join(saved, f"twitch-{c['channel'].lower()}.json")
            return twitch_items(read_json(p, "a saved Helix /videos reply") if os.path.exists(p) else {}, c)
        return twitch_items(twitch.videos(c["channel"]), c)
    if saved:
        p = os.path.join(saved, f"youtube-{c['channel']}.xml")
        if not os.path.exists(p):
            return []
        with open(p, "rb") as fh:
            return youtube_items(fh.read(), c)
    return youtube_items(http(YT_FEED + c["channel"]), c)


# ---- the queue

def load_queue(path):
    if not os.path.exists(path):
        return {"items": {}}
    q = read_json(path, "the discovery queue")
    if not isinstance(q, dict) or not isinstance(q.get("items"), dict):
        die(f"{rel(path)} isn't a discovery queue; move it aside and poll again")
    return q


def item_key(c, v):
    return ("tw-" if c["platform"] == "TWITCH" else "yt-") + v["video_id"]


def ready_at(c, v):
    settle = c.get("settle_minutes", DEFAULT_SETTLE_MIN)
    end = v["started_at"] + datetime.timedelta(seconds=v["duration_s"] or 0)
    return end + datetime.timedelta(minutes=settle)


def refresh(q, creators_by_id, refused_ids):
    """Waiting items whose time came become ready; items of creators no longer permitted are blocked."""
    now = now_utc()
    for k, it in q["items"].items():
        if it["status"] in ("waiting", "ready") and (it["creator"] in refused_ids or it["creator"] not in creators_by_id):
            it["status"], it["note"] = "blocked", "the creator's permission no longer holds"
        elif it["status"] == "waiting" and not it.get("live") and parse_time(it["ready_at"]) <= now:
            it["status"] = "ready"


def poll(args, path):
    creators = load_creators(path)
    active, refused = split_creators(creators, path)
    qp = queue_path(path)
    q = load_queue(qp)
    now = now_utc()
    twitch = Twitch()
    added, problems = 0, []
    for c, _ in active:
        # credit-only asks nobody, so nothing is "before the yes": any VOD within max_age_days counts
        granted = datetime.date.min if c["permission"].get("basis") == "credit-only" else day(c["permission"]["granted_at"])
        oldest = now - datetime.timedelta(days=c.get("max_age_days", DEFAULT_MAX_AGE_DAYS))
        try:
            vids = fetch(c, args.saved, twitch)
        except RuntimeError as e:
            problems.append(f"{c['id']}: {e}")
            continue
        for v in vids:
            if v["started_at"] < oldest or v["started_at"].date() < granted:
                continue
            k = item_key(c, v)
            if k in q["items"]:
                it = q["items"][k]
                if it["status"] == "waiting":   # a live VOD grows; take the newest length
                    it.update(duration_s=v["duration_s"], live=v["live"], ready_at=iso(ready_at(c, v)))
                continue
            q["items"][k] = {"creator": c["id"], "platform": c["platform"], "video_id": v["video_id"],
                             "title": v["title"], "url": v["url"], "kind": v["kind"],
                             "recorded": v["started_at"].date().isoformat(), "started_at": iso(v["started_at"]),
                             "duration_s": v["duration_s"], "live": v["live"], "ready_at": iso(ready_at(c, v)),
                             "found_at": iso(now), "status": "waiting"}
            added += 1
    refresh(q, {c["id"]: c for c in creators}, {c["id"] for c, _ in refused})
    write_json(qp, q)
    print(f"polled {len(active)} creator(s) with permission; {added} new item(s) -> {rel(qp)}")
    for c, why in refused:
        print(f"not polled: {c['id']}: {why}")
    for p in problems:
        print(f"warning: {p}")
    show(q)


def show(q, every=False):
    rows = sorted(q["items"].items(), key=lambda kv: kv[1]["started_at"], reverse=True)
    shown = [(k, it) for k, it in rows if every or it["status"] in ("waiting", "ready")]
    if not shown:
        print("queue: nothing waiting or ready")
        return
    for k, it in shown:
        dur = f"{it['duration_s'] // 60} min" if it.get("duration_s") else "length unknown"
        when = "live now" if it.get("live") else ("ready" if it["status"] == "ready" else f"ready after {it['ready_at']}")
        print(f"{it['status']:8} {k}  {it['creator']}  {it['recorded']}  {dur}  {when}  {it['title'][:60]}"
              + (f"  ({it['note']})" if it.get("note") else ""))


def take(args, path):
    if not args.into:
        die("--take needs --into <campaign folder>")
    creators = {c["id"]: c for c in load_creators(path)}
    qp = queue_path(path)
    q = load_queue(qp)
    it = q["items"].get(args.take)
    if not it:
        die(f"no queue item {args.take}; run --list")
    c = creators.get(it["creator"])
    prob = "the creator is no longer in the creators file" if not c else \
        permission_problem(c, os.path.dirname(path), now_utc().date())
    if prob:
        it["status"], it["note"] = "blocked", prob
        write_json(qp, q)
        die(f"{args.take} is blocked: {it['creator']}: {prob}")
    refresh(q, creators, set())
    if it["status"] != "ready":
        die(f"{args.take} is {it['status']}" + (": the broadcast is still live or processing; poll again later"
                                               if it["status"] == "waiting" else ""))
    folder = os.path.abspath(args.into)
    os.makedirs(folder, exist_ok=True)
    name = f"{it['creator']}-{it['recorded']}-{it['video_id']}.mp4"
    cmd = ["yt-dlp", "-f", "bv*[height<=1080]+ba/b[height<=1080]/b", "--merge-output-format", "mp4",
           "-o", os.path.join(folder, name), it["url"]]
    camp = os.path.join(folder, "campaign.json")
    if os.path.exists(camp):
        cj = read_json(camp, "the campaign this VOD is for")
        f = cj.setdefault("footage", {}) if isinstance(cj, dict) else None
        if not isinstance(f, dict):
            die(f"{rel(camp)}: footage must be an object")
        files = f.get("files") or []
        if name not in files:
            files.append(name)
        f["files"] = files
        f["dates"] = dict(f.get("dates") or {}, **{name: it["recorded"]})
        srcs = f.get("sources") or []
        if it["url"] not in srcs:
            srcs.append(it["url"])
        f["sources"] = srcs
        cr = f.get("creator")
        if cr is None:
            f["creator"] = it["creator"]   # whose footage this is, for the permission checks (permissions.md)
        elif isinstance(cr, dict):
            cr[name] = it["creator"]
        elif cr != it["creator"]:
            f["creator"] = {x: cr for x in files if x != name}
            f["creator"][name] = it["creator"]
        write_json(camp, cj)
        print(f"added {name} (recorded {it['recorded']}) to {rel(camp)} footage")
    else:
        print(f"note: no campaign.json in {rel(folder)} yet; add {name} to footage.files and "
              f"\"{name}\": \"{it['recorded']}\" to footage.dates when you write it")
    it.update(status="taken", taken_into=folder.replace(os.sep, "/"), file=name, taken_at=iso(now_utc()))
    write_json(qp, q)
    if args.download:
        if not shutil.which("yt-dlp"):
            die("yt-dlp isn't installed (pip install yt-dlp); run the command above by hand instead")
        print("downloading " + it["url"])
        r = subprocess.run(cmd)
        if r.returncode != 0:
            die("yt-dlp failed; the item stays taken, run the command again: " + " ".join(cmd))
        print(f"saved {rel(os.path.join(folder, name))}")
    else:
        print("download it with:\n  " + " ".join(f'"{a}"' if re.search(r"[\s\[\]*+/]", a) and not a.startswith("http") else a
                                                 for a in cmd))
    print(f"permission: {c['permission']['granted_by']}, {c['permission']['granted_at']}, proof {c['permission']['evidence']}")


def main():
    ap = argparse.ArgumentParser(description="Find new VODs from permitted creators and queue them for clipping.")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--check", action="store_true", help="check the creators file")
    g.add_argument("--poll", action="store_true", help="fetch new VODs into the queue")
    g.add_argument("--list", action="store_true", help="show the queue (--all for taken, skipped and blocked too)")
    g.add_argument("--take", metavar="ITEM", help="take a ready VOD into a campaign folder")
    g.add_argument("--skip", metavar="ITEM", help="drop a queued VOD")
    ap.add_argument("--creators", help="the creators file (default <home>/creators.json)")
    ap.add_argument("--saved", help="a folder of saved replies (twitch-<login>.json, youtube-<channel id>.xml)")
    ap.add_argument("--into", help="with --take: the campaign folder")
    ap.add_argument("--download", action="store_true", help="with --take: run yt-dlp")
    ap.add_argument("--all", action="store_true", help="with --list: every item")
    args = ap.parse_args()
    path = creators_path(args.creators)
    if args.check:
        active, refused = split_creators(load_creators(path), path)
        for c, _ in active:
            print(f"ok: {c['id']} ({c['platform']} {c['channel']}), permission from {c['permission']['granted_by']}"
                  f" on {c['permission']['granted_at']}" + (f", until {c['permission']['expires']}"
                                                            if c['permission'].get('expires') else ""))
        for c, why in refused:
            print(f"refused: {c['id']}: {why}")
        print(f"{len(active)} creator(s) can be polled, {len(refused)} can't")
    elif args.poll:
        poll(args, path)
    elif args.list:
        creators = load_creators(path)
        _, refused = split_creators(creators, path)
        qp = queue_path(path)
        q = load_queue(qp)
        refresh(q, {c["id"]: c for c in creators}, {c["id"] for c, _ in refused})
        write_json(qp, q)
        show(q, every=args.all)
    elif args.take:
        take(args, path)
    else:
        qp = queue_path(path)
        q = load_queue(qp)
        if args.skip not in q["items"]:
            die(f"no queue item {args.skip}; run --list")
        q["items"][args.skip]["status"] = "skipped"
        write_json(qp, q)
        print(f"skipped {args.skip}")


if __name__ == "__main__":
    guard(main)
