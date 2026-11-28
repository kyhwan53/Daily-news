"""PLANT section: plant engineering reading from a Naver blog (pumps, piping, valves, fluids, materials ...).

Per day (config.toml [plant]):
  - "새 글"     the newest post (in the wanted categories) not shown yet, if it is recent
  - "이어 읽기" the oldest unseen post of that day's category in `rotation`, so series like (1)(2)(3) come in order
Only the title, category, a two-sentence lead taken from the post and the link are used (no full text).
The post list is cached in state.json (`plant_pool`): the first run reads the whole archive, later runs only
the newest page. Every fetch is best-effort: failures just shorten or drop the section.
"""
import json
import re
import urllib.parse
import urllib.request
from html import escape, unescape

UA = {"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X)", "Referer": "https://m.blog.naver.com/"}
FRESH_POSTS = 8      # "new" = among the newest 8 wanted posts
LEAD_CHARS = 230


def _get(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
        return r.read().decode("utf-8", "replace")


def _categories(blog):
    """{categoryNo: name} for sub-categories of the blog."""
    d = json.loads(_get(f"https://m.blog.naver.com/api/blogs/{blog}/category-list"))["result"]["mylogCategoryList"]
    return {c["categoryNo"]: c["categoryName"] for c in d if c.get("parentCategoryNo")}


def _list_page(blog, parent, page):
    t = _get(f"https://blog.naver.com/PostTitleListAsync.naver?blogId={blog}&viewdate=&currentPage={page}"
             f"&categoryNo={parent}&parentCategoryNo={parent}&countPerPage=30")
    # the response ends with an HTML pagination field containing stray backslashes: cut it off before parsing
    return json.loads(t.split(',"pagingHtml"')[0] + "}").get("postList") or []


def _refresh(pool, blog, parent, names):
    """Merge posts into `pool` ({logNo: [category name, title]}); everything when empty, else the newest page."""
    page, last = 1, (1 if pool else 40)   # empty pool: whole archive; else only the newest page
    while page <= last:
        posts = _list_page(blog, parent, page)
        if not posts:
            break
        for p in posts:
            name = names.get(int(p["categoryNo"]))
            if name:
                pool[p["logNo"]] = [name, urllib.parse.unquote_plus(p["title"])]
        page += 1


def _lead(blog, log_no, title=""):
    """First two sentences of the post (mobile page), or ''."""
    try:
        html = _get(f"https://m.blog.naver.com/{blog}/{log_no}")
    except Exception:  # noqa: BLE001
        return ""
    paras = re.findall(r'class="se-text-paragraph[^"]*"[^>]*>(.*?)</p>', html, re.S)
    texts = [re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", "", p))).strip() for p in paras]
    texts = [t for t in texts if len(t) > 25 and not t.startswith("[그림") and "ⓒ" not in t][1:3]  # [0] is the title
    text = " ".join(texts)
    if title and text.startswith(title[:20]):  # some posts repeat the title as their first line
        text = text[len(title):].strip() if text.startswith(title) else text
    sentences = re.split(r"(?<=[.다])\s+(?=\S)", text)
    out = ""
    for s in sentences[:2]:
        if len(out) + len(s) > LEAD_CHARS and out:
            break
        out = (out + " " + s).strip()
    return out[:LEAD_CHARS + 60]


def pick(day, state, cfg):
    cache = state.setdefault("plant", {})
    if str(day) in cache:
        return cache[str(day)]
    blog, parent = cfg["blog"], cfg["parent_category"]
    wanted = set(cfg["rotation"])
    pool = state.setdefault("plant_pool", {})
    try:
        names = _categories(blog)
        names = {no: n for no, n in names.items() if n in wanted}
        _refresh(pool, blog, parent, names)
    except Exception as e:  # noqa: BLE001 - the cached pool (if any) still works
        print(f"  (plant list failed: {e})")
    seen = set(state.setdefault("plant_seen", []))
    ids = sorted((i for i, (cat, _) in pool.items() if cat in wanted), key=int)   # logNo grows with time
    unseen = [i for i in ids if i not in seen]
    picks = []

    def add(log_no, kind):
        cat, title = pool[log_no]
        seen.add(log_no)
        picks.append({"kind": kind, "label": cat, "title": title, "link": f"https://blog.naver.com/{blog}/{log_no}",
                      "summary": _lead(blog, log_no, title)})

    fresh = [i for i in ids[-FRESH_POSTS:] if i not in seen]
    if fresh and cfg["per_day"] > 0:
        add(fresh[-1], "새 글")
    rot = cfg["rotation"]
    for k in range(len(rot)):
        if len(picks) >= cfg["per_day"]:
            break
        cat = rot[(day.toordinal() + k) % len(rot)]
        nxt = next((i for i in unseen if pool[i][0] == cat and i not in seen), None)
        if nxt:
            add(nxt, "이어 읽기")
    if len(picks) < cfg["per_day"]:  # rotation categories used up: anything left, oldest first
        for i in unseen:
            if i not in seen and len(picks) < cfg["per_day"]:
                add(i, "이어 읽기")
    state["plant_seen"] = sorted(seen, key=int)[-1000:]
    cache[str(day)] = picks
    for old in sorted(cache)[:-30]:
        del cache[old]
    return picks


def render(picks):
    if not picks:
        return ""
    card = "background:#fff;border:1px solid #e3e6ea;border-radius:10px;padding:14px 16px;margin:0 0 10px"
    tag = "display:inline-block;font-size:11px;font-weight:600;color:#fff;background:#0f766e;border-radius:4px;padding:2px 7px"
    out = ""
    for p in picks:
        out += (f"<div style='{card}'><span style='{tag}'>{escape(p['label'])}</span>"
                f"<span style='font-size:12px;color:#6b7280;margin-left:6px'>{escape(p['kind'])}</span>"
                f"<div style='font-size:16px;font-weight:600;margin:8px 0 4px'>"
                f"<a style='color:#111;text-decoration:none' href='{escape(p['link'])}'>{escape(p['title'])}</a></div>"
                + (f"<div style='font-size:13px;color:#4b5563;line-height:1.55'>{escape(p['summary'])}</div>" if p.get("summary") else "")
                + f"<div style='font-size:13px;margin-top:8px'><a style='color:#0f766e;text-decoration:none' href='{escape(p['link'])}'>블로그에서 읽기 →</a></div></div>")
    return out
