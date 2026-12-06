#!/usr/bin/env python3
"""Test discover.py from saved Twitch and YouTube replies: no network, no download.

    python3 tests/discover_check.py

Covers the permission rules (no proof, expired, revoked, not yet granted, scope), the queue
(waiting until the broadcast settles, a live VOD held, too old, before the permission, Shorts left
out, no duplicates), --take into a campaign folder (footage files, dates and sources added) and a
creator whose permission is withdrawn after the poll.
"""
import json, os, re, shutil, subprocess, sys, tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "skills", "ai-clipping-skill", "scripts", "discover.py")
failed, checks = [], [0]
NOW = "2026-12-06T12:00:00Z"


def ok(cond, msg):
    checks[0] += 1
    if not cond:
        failed.append(msg)
        print("FAIL", msg)


def run(home, *args, expect=0, now=NOW):
    env = dict(os.environ, AI_CLIPPING_HOME=home, CLIP_NOW=now)
    for k in ("TWITCH_CLIENT_ID", "TWITCH_CLIENT_SECRET", "TWITCH_APP_TOKEN", "CLIP_DEBUG"):
        env.pop(k, None)
    r = subprocess.run([sys.executable, SCRIPT] + list(args), capture_output=True, text=True, encoding="utf-8",
                       errors="replace", env=env, cwd=home)
    out = r.stdout + r.stderr
    ok("Traceback" not in out, f"{args} crashed:\n{out}")
    ok(r.returncode == expect, f"{args} exited {r.returncode}, expected {expect}:\n{out}")
    return out


def wjson(path, data):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=1)


def rjson(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def perm(**kw):
    p = {"granted_by": "Example Streamer, by email", "granted_at": "2026-11-20", "evidence": "permissions/ok.txt",
         "expires": None, "scope": ["vods"]}
    p.update(kw)
    return p


YT_ID = "UC" + "a" * 22
YT_FEED = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" xmlns:media="http://search.yahoo.com/mrss/" xmlns="http://www.w3.org/2005/Atom">
 <entry><yt:videoId>AbC123xyz_-</yt:videoId><title>Full stream: ranked grind</title>
  <link rel="alternate" href="https://www.youtube.com/watch?v=AbC123xyz_-"/><published>2026-12-05T20:00:00+00:00</published></entry>
 <entry><yt:videoId>Short000001</yt:videoId><title>a short</title>
  <link rel="alternate" href="https://www.youtube.com/shorts/Short000001"/><published>2026-12-05T21:00:00+00:00</published></entry>
 <entry><yt:videoId>Old00000001</yt:videoId><title>old one</title>
  <link rel="alternate" href="https://www.youtube.com/watch?v=Old00000001"/><published>2026-10-01T20:00:00+00:00</published></entry>
</feed>"""

TWITCH = {"data": [
    {"id": "1001", "stream_id": None, "type": "archive", "title": "Sunday stream", "created_at": "2026-12-05T18:00:00Z",
     "duration": "3h12m5s"},
    {"id": "1002", "stream_id": "555", "type": "archive", "title": "LIVE now", "created_at": "2026-12-06T10:00:00Z",
     "duration": "1h58m0s"},
    {"id": "1003", "stream_id": None, "type": "highlight", "title": "a highlight", "created_at": "2026-12-04T18:00:00Z",
     "duration": "5m0s"},
    {"id": "1004", "stream_id": None, "type": "archive", "title": "before the yes", "created_at": "2026-11-18T18:00:00Z",
     "duration": "2h0m0s"},
    {"id": "1005", "stream_id": None, "type": "archive", "title": "just ended", "created_at": "2026-12-06T09:00:00Z",
     "duration": "2h45m0s"},
]}


def main():
    home = tempfile.mkdtemp(prefix="discover-test-")
    try:
        os.makedirs(os.path.join(home, "permissions"))
        with open(os.path.join(home, "permissions", "ok.txt"), "w") as fh:
            fh.write("Yes, clip my streams. (made-up test permission)\n")
        saved = os.path.join(home, "saved")
        os.makedirs(saved)
        wjson(os.path.join(saved, "twitch-examplestreamer.json"), TWITCH)
        with open(os.path.join(saved, f"youtube-{YT_ID}.xml"), "w", encoding="utf-8") as fh:
            fh.write(YT_FEED)
        creators = {"creators": [
            {"id": "example-streamer", "platform": "TWITCH", "channel": "ExampleStreamer", "permission": perm()},
            {"id": "example-tuber", "platform": "YOUTUBE", "channel": YT_ID, "permission": perm()},
            {"id": "no-proof", "platform": "TWITCH", "channel": "someone_else", "permission": perm(evidence="missing.pdf")},
            {"id": "expired", "platform": "TWITCH", "channel": "expired_one", "permission": perm(expires="2026-12-01")},
            {"id": "revoked", "platform": "TWITCH", "channel": "revoked_one", "permission": perm(revoked="2026-12-02")},
            {"id": "nothing", "platform": "TWITCH", "channel": "nothing_here"},
            {"id": "future", "platform": "TWITCH", "channel": "future_one", "permission": perm(granted_at="2026-12-10")},
        ]}
        cpath = os.path.join(home, "creators.json")
        wjson(cpath, creators)

        out = run(home, "--check")
        ok("2 creator(s) can be polled, 5 can't" in out, f"--check counts:\n{out}")
        for needle in ("isn't a file", "expired on 2026-12-01", "revoked on 2026-12-02", "no permission on file", "in the future"):
            ok(needle in out, f"--check should say '{needle}':\n{out}")

        out = run(home, "--poll", "--saved", saved)
        q = rjson(os.path.join(home, "discovery-queue.json"))["items"]
        ok(set(q) == {"tw-1001", "tw-1002", "tw-1005", "yt-AbC123xyz_-"}, f"queued items: {sorted(q)}")
        ok(q["tw-1001"]["status"] == "ready" and q["tw-1001"]["recorded"] == "2026-12-05", f"tw-1001: {q['tw-1001']}")
        ok(q["tw-1002"]["live"] and q["tw-1002"]["status"] == "waiting", f"a live VOD waits: {q['tw-1002']}")
        ok(q["tw-1005"]["status"] == "waiting", f"a VOD 15 min after the end waits for settle: {q['tw-1005']}")
        ok("not polled: expired" in out, f"refused creators are named:\n{out}")

        run(home, "--poll", "--saved", saved)
        ok(len(rjson(os.path.join(home, "discovery-queue.json"))["items"]) == 4, "a second poll adds no duplicates")

        out = run(home, "--list", now="2026-12-06T12:30:00Z")
        ok(re.search(r"ready\s+tw-1005", out), f"tw-1005 is ready after the settle time:\n{out}")

        out = run(home, "--take", "tw-1002", "--into", "camp", expect=1)
        ok("still live or processing" in out, f"a live VOD can't be taken:\n{out}")

        camp = os.path.join(home, "camp")
        os.makedirs(camp)
        wjson(os.path.join(camp, "campaign.json"), {"id": "example-bounty", "footage": {"allowed": "the creator's VODs"}})
        out = run(home, "--take", "tw-1001", "--into", "camp")
        cj = rjson(os.path.join(camp, "campaign.json"))["footage"]
        name = "example-streamer-2026-12-05-1001.mp4"
        ok(cj["files"] == [name] and cj["dates"] == {name: "2026-12-05"} and
           cj["sources"] == ["https://www.twitch.tv/videos/1001"], f"campaign footage: {cj}")
        ok("yt-dlp" in out and "twitch.tv/videos/1001" in out, f"--take prints the download command:\n{out}")
        out = run(home, "--take", "tw-1001", "--into", "camp", expect=1)
        ok("is taken" in out, f"an item is taken once:\n{out}")

        run(home, "--skip", "yt-AbC123xyz_-")
        out = run(home, "--list", "--all")
        ok(re.search(r"skipped\s+yt-AbC123xyz_-", out), f"skip is listed:\n{out}")

        creators["creators"][0]["permission"]["revoked"] = True
        wjson(cpath, creators)
        out = run(home, "--take", "tw-1005", "--into", "camp", now="2026-12-06T13:00:00Z", expect=1)
        ok("blocked" in out and "revoked" in out, f"a withdrawn permission blocks the take:\n{out}")
        out = run(home, "--list", "--all")
        ok(re.search(r"blocked\s+tw-1002", out), f"the creator's other items are blocked:\n{out}")

        # credit-only grants in permissions.json: polled without a permission block; a takedown blocks for good
        cgrant = {"id": "g1", "basis": "credit-only", "granted_at": "2026-12-06", "expires": None,
                  "scope": {"platforms": ["TIKTOK", "INSTAGRAM", "YOUTUBE"], "monetize": True, "sources": [],
                            "credit": "@examplestreamer", "link": "https://twitch.tv/examplestreamer"},
                  "recorded_at": "2026-12-06T09:00:00+00:00"}
        reg = {"creators": {"credit-streamer": {"name": "Credit Streamer", "handles": {}, "grants": [cgrant],
                                                "takedowns": []},
                            "taken-down": {"name": "Taken Down", "handles": {}, "grants": [dict(cgrant)], "takedowns": [],
                                           "blocked": {"at": "2026-12-03T10:00:00+00:00", "reason": "copyright claim"}}}}
        wjson(os.path.join(home, "permissions.json"), reg)
        os.remove(os.path.join(home, "discovery-queue.json"))
        wjson(cpath, {"creators": [
            {"id": "credit-streamer", "platform": "TWITCH", "channel": "ExampleStreamer"},
            {"id": "taken-down", "platform": "TWITCH", "channel": "taken_down", "permission": perm()}]})
        out = run(home, "--check")
        ok("1 creator(s) can be polled, 1 can't" in out and "credit-only" in out, f"credit-only is polled:\n{out}")
        ok("blocked for good" in out, f"a takedown in permissions.json beats the creators file:\n{out}")
        run(home, "--poll", "--saved", saved)
        q = rjson(os.path.join(home, "discovery-queue.json"))["items"]
        ok(q.get("tw-1001", {}).get("status") == "ready", f"credit-only VODs are queued: {sorted(q)}")
        camp2 = os.path.join(home, "camp2")
        os.makedirs(camp2)
        wjson(os.path.join(camp2, "campaign.json"), {"id": "credit", "footage": {"allowed": "their VODs"}})
        run(home, "--take", "tw-1001", "--into", "camp2")
        ok(rjson(os.path.join(camp2, "campaign.json"))["footage"].get("creator") == "credit-streamer",
           "--take names the creator in footage.creator for the permission checks")

        wjson(cpath, {"creators": [{"id": "Bad Id", "platform": "TWITCH", "channel": "x"}]})
        out = run(home, "--check", expect=1)
        ok("error:" in out, f"a bad creators file is a clear error:\n{out}")
        wjson(cpath, {"creators": [{"id": "yt", "platform": "YOUTUBE", "channel": "@handle", "permission": perm()}]})
        out = run(home, "--check", expect=1)
        ok("channel id" in out, f"a YouTube handle is refused:\n{out}")
        out = run(home, "--poll", expect=1)
        ok("error:" in out, "polling a bad file stops")
    finally:
        shutil.rmtree(home, ignore_errors=True)
    stray = [os.path.join(r, f) for r, ds, fs in os.walk(os.path.join(ROOT, "skills")) for f in fs + ds
             if f == "__pycache__" or f.endswith(".pyc")]
    ok(not stray, f"wrote into the skill folder: {stray}")
    print(f"{checks[0]} checks, {len(failed)} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
