"""Loads and validates config.toml (the single place to edit sources and schedule)."""
import tomllib
from pathlib import Path

CONFIG_PATH = Path(__file__).parent / "config.toml"
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
MODES = {"newest", "oldest"}


class ConfigError(SystemExit):
    pass


def load():
    with open(CONFIG_PATH, "rb") as f:
        cfg = tomllib.load(f)
    sources = cfg.get("source", [])
    articles = cfg.get("article", [])
    for a in articles:
        missing = {"key", "section", "label", "rss"} - a.keys()
        if missing:
            raise ConfigError(f"config.toml: article {a.get('key', '?')} missing {sorted(missing)}")
    reports = cfg.get("report", [])
    for r in reports:
        missing = {"key", "label"} - r.keys()
        if missing or ("rss" in r) == ("naver" in r):
            raise ConfigError(f"config.toml: report {r.get('key', '?')} needs key, label and exactly one of rss / naver")
    keys = [s.get("key") for s in sources]
    for s in sources:
        missing = {"key", "label", "rss", "mode"} - s.keys()
        if missing:
            raise ConfigError(f"config.toml: source {s.get('key', '?')} missing {sorted(missing)}")
        if s["mode"] not in MODES:
            raise ConfigError(f"config.toml: source '{s['key']}' mode must be one of {sorted(MODES)}")
    if len(set(keys)) != len(keys):
        raise ConfigError("config.toml: duplicate source keys")
    schedule = cfg.get("schedule", {})
    for i, d in enumerate(DAYS):
        for k in schedule.get(d, []):
            if k not in keys:
                raise ConfigError(f"config.toml: schedule.{d} uses unknown source key '{k}' (defined: {keys})")
    for c in cfg.get("cert", []):
        if not {"name", "url", "subjects"} <= c.keys() or not c["subjects"]:
            raise ConfigError(f"config.toml: cert {c.get('name', '?')} needs name, url and subjects")
    estate = cfg.get("estate", [])
    for e in estate:
        missing = {"key", "label", "queries"} - e.keys()
        if missing:
            raise ConfigError(f"config.toml: estate {e.get('key', '?')} missing {sorted(missing)}")
    if len({e["key"] for e in estate}) != len(estate):
        raise ConfigError("config.toml: duplicate estate keys")
    deals = cfg.get("estate_deals", {})
    for a in deals.get("area", []):
        if not {"code", "label"} <= a.keys():
            raise ConfigError(f"config.toml: estate_deals.area {a.get('label', '?')} needs code and label")
        for w in a.get("watch", []):
            if not {"apt", "label"} <= w.keys():
                raise ConfigError(f"config.toml: estate_deals watch {w} needs apt and label")
    st = cfg.get("settings", {})
    return {
        "estate": estate,
        "estate_settings": cfg.get("estate_settings", {}),
        "estate_deals": deals,
        "sources": sources,
        "articles": articles,
        "reports": reports,
        "schedule": {i: schedule.get(d, []) for i, d in enumerate(DAYS)},  # Mon=0
        "max_minutes": st.get("max_minutes", 30),
        "feed_days": st.get("feed_days", 7),
        "recipient": st.get("recipient", ""),
        "base_url": st.get("base_url", ""),
        "cards_start": st.get("cards_start", "2026-11-05"),
        "meetings": cfg.get("central_banks", {}),
        "plant": cfg.get("plant", {}),
        "blogs": cfg.get("blog", []),
        "certs": cfg.get("cert", []),
        "cert_start": cfg.get("cert_settings", {}).get("start", "2026-12-09"),
    }


_cfg = load()
SOURCES = _cfg["sources"]
ARTICLES = _cfg["articles"]
REPORTS = _cfg["reports"]
SCHEDULE = _cfg["schedule"]
MAX_MINUTES = _cfg["max_minutes"]
FEED_DAYS = _cfg["feed_days"]
RECIPIENT = _cfg["recipient"]
BASE_URL = _cfg["base_url"]
CARDS_START = _cfg["cards_start"]
MEETINGS = _cfg["meetings"]
PLANT = _cfg["plant"]
BLOGS = _cfg["blogs"]
CERTS = _cfg["certs"]
CERT_START = _cfg["cert_start"]
ESTATE = _cfg["estate"]
ESTATE_SETTINGS = _cfg["estate_settings"]
ESTATE_DEALS = _cfg["estate_deals"]
