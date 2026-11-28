"""BLOGS section: new posts from the Naver blogs listed in config.toml ([[blog]]), titles and links only.

Per blog: unseen posts from the last 36 hours (RSS), minus the categories in `skip`, newest first, at most `max`.
Nothing is shown for a blog that has not posted. Picks are cached per day in state.json; the list of shown posts
(`blogs_seen`) keeps the same post from appearing twice. A failing blog just drops out.
"""
import re
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from html import escape

import indicators

UA = {"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X)", "Referer": "https://m.blog.naver.com/"}
WINDOW_HOURS = 36


def _fetch(blog_id):
    req = urllib.request.Request(f"https://rss.blog.naver.com/{blog_id}.xml", headers=UA)
    with urllib.request.urlopen(req, timeout=30) as r:
        root = ET.fromstring(r.read())
    out = []
    for it in root.find("channel").findall("item"):
        guid = (it.findtext("guid") or "").strip()
        pub = it.findtext("pubDate")
        if not guid or not pub:
            continue
        out.append({"guid": guid, "link": guid, "title": (it.findtext("title") or "").strip(),
                    "category": (it.findtext("category") or "").strip(), "pub": parsedate_to_datetime(pub)})
    return out


def pick(day, state, blogs):
    cache = state.setdefault("blogs", {})
    if str(day) in cache:
        return cache[str(day)]
    seen = set(state.setdefault("blogs_seen", []))
    now = datetime(day.year, day.month, day.day, 6, tzinfo=indicators.KST)
    out = []
    for b in blogs:
        try:
            posts = _fetch(b["id"])
        except Exception as e:  # noqa: BLE001 - one dead blog must not break the email
            print(f"  (blog {b['id']} failed: {e})")
            continue
        skip = {s.strip() for s in b.get("skip", [])}
        fresh = [p for p in posts if p["guid"] not in seen and p["category"] not in skip and p["title"]
                 and now - timedelta(hours=WINDOW_HOURS) <= p["pub"] <= now + timedelta(hours=1)]
        fresh.sort(key=lambda p: p["pub"], reverse=True)
        chosen = fresh[:b.get("max", 2)]
        for p in chosen:
            seen.add(p["guid"])
        if chosen:
            out.append({"label": b["label"], "posts": [{"title": p["title"], "link": p["link"], "category": p["category"]} for p in chosen],
                        "more": len(fresh) - len(chosen), "home": f"https://blog.naver.com/{b['id']}"})
    state["blogs_seen"] = sorted(seen)[-800:]
    cache[str(day)] = out
    for old in sorted(cache)[:-14]:
        del cache[old]
    return out


def _cat(name):
    m = re.match(r"^피드메이커\d기\((.*)\)$", name)  # "피드메이커4기(경제)" -> "경제"
    return m.group(1) if m else name


def render(blocks):
    if not blocks:
        return ""
    card = "background:#fff;border:1px solid #e3e6ea;border-radius:10px;padding:12px 16px;margin:0 0 10px"
    html = ""
    for b in blocks:
        rows = "".join(
            f"<li style='margin:0 0 6px'><a style='color:#111;text-decoration:none;font-weight:600' href='{escape(p['link'])}'>{escape(p['title'])}</a>"
            f" <span style='font-size:11px;color:#9ca3af'>{escape(_cat(p['category']))}</span></li>"
            for p in b["posts"])
        more = (f"<div style='font-size:12px;margin-top:2px'><a style='color:#6b7280;text-decoration:none' href='{escape(b['home'])}'>"
                f"새 글 {b['more']}개 더 →</a></div>") if b["more"] > 0 else ""
        html += (f"<div style='{card}'><div style='font-size:12px;font-weight:700;color:#92400e;margin-bottom:6px'>{escape(b['label'])}</div>"
                 f"<ul style='margin:0;padding-left:18px;font-size:14px;line-height:1.45'>{rows}</ul>{more}</div>")
    return html
