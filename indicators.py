"""Market snapshot + economic calendar for the morning email. Every fetch is best-effort:
a failing source just drops its block instead of breaking the email.

Sources (free, no API key):
  - US Treasury daily par yield curve (official CSV)
  - Frankfurter (ECB reference FX rates)
  - Forex Factory weekly calendar JSON (unofficial but widely used; High impact only, KST)
  - Naver Securities mobile JSON (unofficial): KOSPI, KOSDAQ, Korea 3Y government bond, world indices, commodities
  - New York Fed Markets API (official): effective fed funds rate and target range
  - Bank of Korea monetary policy RSS (official): latest base rate decision
  - CNBC Economy RSS and Federal Reserve monetary policy press RSS: headlines (title + link only)
  - Nasdaq earnings calendar JSON (unofficial): large US companies reporting in the next two sessions
"""
import csv
import io
import json
import re
import time
import xml.etree.ElementTree as ET
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html import escape, unescape

KST = timezone(timedelta(hours=9))
UA = {"User-Agent": "daily-news/1.0"}
CAL_CURRENCIES = {"USD", "EUR", "GBP", "JPY", "CNY"}
WORLD = [(".INX", "S&P 500"), (".IXIC", "나스닥"), (".DJI", "다우"), (".STOXX50E", "유로스톡스 50"),
         (".N225", "니케이 225"), (".SSEC", "상해종합"), (".HSI", "항셍")]
COMMODITIES = [("energy", "CLcv1", "WTI"), ("energy", "LCOcv1", "브렌트유"), ("metals", "GCcv1", "금"),
               ("metals", "HGcv1", "구리 (경기 선행)")]
BOK_POLICY_RSS = "https://www.bok.or.kr/portal/bbs/P0000559/news.rss?menuNo=200690"
HEADLINE_FEEDS = [("CNBC", "https://www.cnbc.com/id/20910258/device/rss/rss.html", 3, 2),  # (label, rss, max items, max age days)
                  ("Fed 공식 발표", "https://www.federalreserve.gov/feeds/press_monetary.xml", 2, 7)]


def _get(url, timeout=30, tries=3):
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
                return r.read().decode("utf-8-sig")
        except urllib.error.HTTPError as e:
            if e.code == 429 or i == tries - 1:  # rate limited: retrying right away only makes it worse
                raise
        except Exception:  # noqa: BLE001 - timeouts / resets are worth a retry
            if i == tries - 1:
                raise
        time.sleep(3 * (i + 1))


def _naver_bond(code):
    return json.loads(_get(f"https://m.stock.naver.com/front-api/marketIndex/productDetail?category=bond&reutersCode={code}"))["result"]


def _us_yields_naver():
    cur, prev, asof = {}, {}, None
    for tenor in ("2Y", "10Y", "30Y"):
        r = _naver_bond(f"US{tenor}T=RR")
        cur[tenor] = float(r["closePrice"])
        prev[tenor] = cur[tenor] - float(r["fluctuations"])  # change in percentage points vs the previous close
        asof = asof or r["localTradedAt"][:10]
    out = [(f"US {t}", f"{cur[t]:.2f}%", (cur[t] - prev[t]) * 100, "bp") for t in cur]
    spread, pspread = cur["10Y"] - cur["2Y"], prev["10Y"] - prev["2Y"]
    out.append(("10Y-2Y spread", f"{spread * 100:+.0f}bp", (spread - pspread) * 100, "bp"))
    return asof, out


def treasury_yields(day):
    """US 2Y/10Y/30Y. Naver's quotes first: Treasury publishes the official curve after the 06:00 KST run (some
    days not until the next US evening), so the CSV left the email two to four days behind. The CSV is the fallback."""
    try:
        return _us_yields_naver()
    except Exception as e:  # noqa: BLE001
        print(f"  (US yields from Naver failed, using the Treasury CSV: {e})")
    rows = []
    for year in (day.year, day.year - 1):  # fall back to last year right after New Year
        url = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
               f"daily-treasury-rates.csv/{year}/all?type=daily_treasury_yield_curve&field_tdr_date_value={year}&page&_format=csv")
        rows = list(csv.DictReader(io.StringIO(_get(url))))
        if len(rows) >= 2:
            break
    if len(rows) < 2:
        return None
    cur, prev = rows[0], rows[1]  # newest first
    out = []
    for tenor in ("2 Yr", "10 Yr", "30 Yr"):
        c, p = float(cur[tenor]), float(prev[tenor])
        out.append((f"US {tenor.replace(' Yr', 'Y')}", f"{c:.2f}%", (c - p) * 100, "bp"))
    spread = float(cur["10 Yr"]) - float(cur["2 Yr"])
    pspread = float(prev["10 Yr"]) - float(prev["2 Yr"])
    out.append(("10Y-2Y spread", f"{spread * 100:+.0f}bp", (spread - pspread) * 100, "bp"))
    return cur["Date"], out


def fx(day):
    url = f"https://api.frankfurter.dev/v1/{day - timedelta(days=10)}..{day}?base=USD&symbols=KRW,JPY,EUR"
    rates = json.loads(_get(url))["rates"]
    dates = sorted(rates)
    if len(dates) < 2:
        return None
    cur, prev = rates[dates[-1]], rates[dates[-2]]
    out = []
    for sym, name, fmt in (("KRW", "USD/KRW", "{:,.1f}"), ("JPY", "USD/JPY", "{:.2f}"), ("EUR", "USD/EUR", "{:.4f}")):
        pct = (cur[sym] / prev[sym] - 1) * 100
        out.append((name, fmt.format(cur[sym]), pct, "%"))
    return dates[-1], out


def korea(day):
    out, asof = [], None
    for code, name in (("KOSPI", "KOSPI"), ("KOSDAQ", "KOSDAQ")):
        # The last daily close, not the live quote: before the open (06:00 KST) the live quote shows yesterday's
        # close stamped with today's date and a change of 0.00%, so the email showed "–" every morning.
        it = json.loads(_get(f"https://m.stock.naver.com/api/index/{code}/price?pageSize=1&page=1"))[0]
        asof = asof or it["localTradedAt"][:10]
        out.append((name, it["closePrice"], float(it["fluctuationsRatio"]), "%"))
    bond = _naver_bond("KR3YT=RR")
    out.append(("KR 3Y", f"{float(bond['closePrice']):.2f}%", float(bond["fluctuations"]) * 100, "bp"))
    return asof, out


def _rows(fetch, items):
    """One row per item; a failing item is skipped so the rest of the table still shows."""
    out, asof = [], None
    for item in items:
        try:
            name, value, pct, traded = fetch(*item)
        except Exception as e:  # noqa: BLE001
            print(f"  (indicator {item[-1]} failed: {e})")
            continue
        asof = asof or traded[:10]
        out.append((name, value, pct, "%"))
    if not out:
        raise RuntimeError("all items failed")
    return asof, out


def _index(code, name):
    it = json.loads(_get(f"https://api.stock.naver.com/index/{code}/basic"))
    return name, it["closePrice"], float(it["fluctuationsRatio"]), it["localTradedAt"]


def world(day):
    return _rows(_index, WORLD)


def commodities(day):
    def one(cat, code, name):
        it = json.loads(_get(f"https://m.stock.naver.com/front-api/marketIndex/productDetail?category={cat}&reutersCode={code}"))["result"]
        return name, "$" + it["closePrice"], float(it["fluctuationsRatio"]), it["localTradedAt"]
    asof, rows = _rows(one, COMMODITIES)
    try:
        rows.append(_index(".VIX", "VIX (공포 지수)")[:3] + ("%",))
    except Exception as e:  # noqa: BLE001
        print(f"  (indicator VIX failed: {e})")
    return asof, rows


def _bok_rate():
    """Latest base rate from the BOK policy RSS: '기준금리를 현재의 3.00% 수준에서 유지' or '... 3.00%에서 2.75%로 인하'."""
    for item in ET.fromstring(_get(BOK_POLICY_RSS)).find("channel").findall("item"):
        title = item.findtext("title") or ""
        if not title.startswith("통화정책방향"):
            continue
        text = item.findtext("description") or ""
        for _ in range(3):
            text = unescape(text)
        text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text))
        m = re.search(r"기준금리를[^.]*?([\d.]+)\s*%[^.]*?(?:([\d.]+)\s*%\s*로|유지)", text)
        if m:
            return {"rate": f"{m.group(2) or m.group(1)}%", "decision": title.removeprefix("통화정책방향").strip("() ")}
        return None
    return None


BOK_SCHEDULE = "https://www.bok.or.kr/portal/singl/crncyPolicyDrcMtg/listYear.do?mtgSe=A&menuNo=200755&pYear={}"


def bok_meetings(year):
    """Rate-decision dates ('YYYY-MM-DD') the BOK has published for `year` (empty until it announces them)."""
    html = _get(BOK_SCHEDULE.format(year))
    text = re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", re.sub(r"<script.*?</script>|<style.*?</style>", " ", html, flags=re.S))))
    return [f"{year}-{m}-{d}" for m, d in re.findall(r"(\d{2})월 (\d{2})일\([월화수목금토일]\)", text)]


def central_banks(day, meetings=None):
    """Fed target range + EFFR (NY Fed) and the BOK base rate from its latest decision; next meetings from config."""
    meetings = meetings or {}
    out = {}
    try:
        r = json.loads(_get("https://markets.newyorkfed.org/api/rates/unsecured/effr/last/1.json"))["refRates"][0]
        out["fed"] = {"range": f"{r['targetRateFrom']:.2f}–{r['targetRateTo']:.2f}%", "effr": f"{r['percentRate']:.2f}%",
                      "asof": r["effectiveDate"]}
    except Exception as e:  # noqa: BLE001
        print(f"  (fed rate failed: {e})")
    try:
        if bok := _bok_rate():
            out["bok"] = bok
    except Exception as e:  # noqa: BLE001
        print(f"  (bok rate failed: {e})")
    bok_dates = list(meetings.get("bok", []))
    try:
        for year in (day.year, day.year + 1):
            bok_dates += bok_meetings(year)
            if any(date.fromisoformat(d) >= day for d in bok_dates):
                break
    except Exception as e:  # noqa: BLE001 - fall back to the dates in config
        print(f"  (bok schedule failed: {e})")
    for key, dates in (("fed", meetings.get("fomc", [])), ("bok", bok_dates)):
        nxt = next((d for d in sorted(set(dates)) if date.fromisoformat(d) >= day), None)
        if key in out:
            out[key]["next"] = nxt   # None = not announced yet
    if not out:
        raise RuntimeError("no central bank data")
    return out


def headlines(day):
    out = []
    for label, url, n, max_age in HEADLINE_FEEDS:
        try:
            items = ET.fromstring(_get(url)).find("channel").findall("item")
        except Exception as e:  # noqa: BLE001
            print(f"  (headlines {label} failed: {e})")
            continue
        kept = 0
        for it in items:
            pub = it.findtext("pubDate")
            if pub and parsedate_to_datetime(pub).astimezone(KST).date() < day - timedelta(days=max_age):
                continue
            title, link = (it.findtext("title") or "").strip(), (it.findtext("link") or "").strip()
            if title and link and kept < n:
                out.append((label, title, link))
                kept += 1
    return out


EARNINGS_MIN_CAP = 100e9   # only companies worth $100B+ (the ones that move the index)
EARNINGS_PER_DAY = 8
EARNINGS_TIME = {"time-pre-market": "장 전 · 한국 밤", "time-after-hours": "장 마감 후 · 한국 다음 날 새벽"}
WEEK_KO = "월화수목금토일"


def earnings(day, sessions=2):
    """Largest US companies reporting in the next `sessions` US trading days (the US date equals the KST date
    at send time: 06:00 KST is the previous US evening)."""
    dates, d = [], day
    while len(dates) < sessions:
        if d.weekday() < 5:
            dates.append(d)
        d += timedelta(days=1)
    out = []
    for us in dates:
        req = urllib.request.Request(f"https://api.nasdaq.com/api/calendar/earnings?date={us}",
                                     headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)", "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            rows = (json.loads(r.read()).get("data") or {}).get("rows") or []
        cap = lambda x: float(re.sub(r"[^\d.]", "", x.get("marketCap") or "") or 0)  # noqa: E731
        big = sorted((x for x in rows if cap(x) >= EARNINGS_MIN_CAP), key=cap, reverse=True)[:EARNINGS_PER_DAY]
        out.append((us, [(x["symbol"], x["name"], EARNINGS_TIME.get(x.get("time"), "시간 미정"),
                          x.get("epsForecast") or "", cap(x)) for x in big]))
    return out


def _calendar_items(day, cache):
    """Fetch the weekly calendar; this host rate-limits hard (429), so fall back to the last
    successful copy kept in `cache` (persisted in state.json) while it still covers `day`."""
    try:
        items = json.loads(_get("https://nfs.faireconomy.media/ff_calendar_thisweek.json"))
        cache["items"] = items
        return items
    except Exception as e:  # noqa: BLE001
        items = cache.get("items") or []
        dates = [datetime.fromisoformat(i["date"]).astimezone(KST).date() for i in items]
        if dates and min(dates) <= day <= max(dates):
            print(f"  (calendar fetch failed: {e}; using cached copy)")
            return items
        raise


def calendar(day, cache=None, days=3):
    items = _calendar_items(day, cache if cache is not None else {})
    start = datetime(day.year, day.month, day.day, tzinfo=KST)
    end = start + timedelta(days=days)
    out = []
    for it in items:
        if it.get("impact") != "High" or it.get("country") not in CAL_CURRENCIES:
            continue
        when = datetime.fromisoformat(it["date"]).astimezone(KST)
        if start <= when < end:
            out.append((when, it))
    out.sort(key=lambda x: x[0])
    return out


def snapshot(day, cache=None, meetings=None):
    """Returns dict with optional keys: yields, fx, calendar. Never raises.
    `cache` is a dict persisted by the caller (used for the rate-limited calendar)."""
    data = {}
    cache = cache if cache is not None else {}
    for key, fn in (("korea", korea), ("yields", treasury_yields), ("fx", fx), ("world", world), ("commodities", commodities),
                    ("banks", lambda d: central_banks(d, meetings)), ("headlines", headlines), ("earnings", earnings),
                    ("calendar", lambda d: calendar(d, cache))):
        try:
            data[key] = fn(day)
        except Exception as e:  # noqa: BLE001 - best effort per block
            print(f"  (indicator {key} failed: {e})")
    return data


def _arrow(delta, unit):
    if abs(delta) < (0.05 if unit == "%" else 0.5):
        return "<span style='color:#6b7280'>–</span>"
    color = "#d93025" if delta > 0 else "#1a73e8"  # up red, down blue (KR convention)
    sign = "▲" if delta > 0 else "▼"
    val = f"{abs(delta):.2f}%" if unit == "%" else f"{abs(delta):.0f}bp"
    return f"<span style='color:{color}'>{sign} {val}</span>"


def _md(d):
    return f"{int(d[5:7])}/{int(d[8:10])}"


CARD = "background:#fff;border:1px solid #e3e6ea;border-radius:10px;padding:12px 16px;margin:0 0 10px"
HEAD = "font-size:12px;font-weight:700;letter-spacing:.06em;color:#6b7280;margin:16px 0 6px"


def render_overnight(data, report_cards=""):
    """The US close (S&P 500, Nasdaq, Dow, VIX), then the latest broker market report. The reports come out after
    the 06:00 KST send, so on their own they always described the session before last."""
    rows = [r for r in (data.get("world") or (None, []))[1] if r[0] in ("S&P 500", "나스닥", "다우")]
    rows += [r for r in (data.get("commodities") or (None, []))[1] if r[0].startswith("VIX")]
    close = ""
    if rows:
        asof = data["world"][0] if data.get("world") else ""
        cells = "".join(f"<td style='padding:2px 10px 2px 0;vertical-align:top'><div style='font-size:12px;color:#6b7280'>"
                        f"{escape(n.replace(' (공포 지수)', ''))}</div><div style='font-size:15px;font-weight:700'>{escape(v)}</div>"
                        f"<div style='font-size:12px'>{_arrow(d, u)}</div></td>" for n, v, d, u in rows)
        close = (f"<div style='{CARD}'><div style='font-size:12px;color:#6b7280;margin-bottom:4px'>미국 마감"
                 f"{' · ' + _md(asof) + ' (미국 날짜)' if asof else ''}</div><table style='width:100%'><tr>{cells}</tr></table></div>")
    if not (close or report_cards):
        return ""
    return f"<div style='{HEAD}'>OVERNIGHT · 밤사이 미국</div>{close}{report_cards}"


def render_banks(data):
    """Next rate decisions of the Fed and the BOK, with the current rates."""
    banks = data.get("banks") or {}
    cells = []
    if "fed" in banks:
        f = banks["fed"]
        cells.append(("미 연준 FOMC", f"다음 결정 {_md(f['next'])}" if f.get("next") else "일정 미발표",
                      f"현재 {f['range']}" + ("<br>한국은 다음 날 새벽" if f.get("next") else "")))
    if "bok" in banks:
        b = banks["bok"]
        cells.append(("한국은행 금통위", f"다음 결정 {_md(b['next'])}" if b.get("next") else "일정 미발표",
                      f"현재 {escape(b['rate'])} (최근 {escape(b['decision'])})" + ("" if b.get("next") else "<br>한국은행이 다음 일정을 아직 공표하지 않음")))
    if not cells:
        return ""
    tds = "".join(f"<td style='vertical-align:top;padding:4px 10px 4px 0;width:50%'><div style='font-size:12px;color:#6b7280'>{escape(t)}</div>"
                  f"<div style='font-size:17px;font-weight:700'>{escape(v)}</div><div style='font-size:12px;color:#6b7280'>{sub}</div></td>"
                  for t, v, sub in cells)
    return f"<div style='{HEAD}'>NEXT RATE DECISIONS · 다음 금리 결정</div><div style='{CARD}'><table style='width:100%'><tr>{tds}</tr></table></div>"


def render_headlines(data):
    if not data.get("headlines"):
        return ""
    lis = "".join(f"<li style='margin:0 0 5px'><a style='color:#111;text-decoration:none' href='{escape(link)}'>{escape(t)}</a>"
                  f" <span style='color:#6b7280;font-size:12px'>· {escape(label)}</span></li>" for label, t, link in data["headlines"])
    return (f"<div style='{HEAD}'>HEADLINES · 해외 경제 헤드라인</div><div style='{CARD}'>"
            f"<ul style='margin:0;padding-left:18px;font-size:13.5px;line-height:1.5'>{lis}</ul></div>")


def render(data):
    """MARKETS table: Korea, US Treasuries, FX."""
    rows_html = ""
    for key in ("korea", "yields", "fx"):
        if data.get(key):
            asof, rows = data[key]
            rows_html += "".join(
                f"<tr><td style='padding:3px 0'>{escape(n)}</td><td style='text-align:right;font-weight:600'>{escape(v)}</td>"
                f"<td style='text-align:right;padding-left:12px;font-size:13px'>{_arrow(d, u)}</td></tr>"
                for n, v, d, u in rows
            ) + f"<tr><td colspan=3 style='font-size:11px;color:#9ca3af;padding-bottom:6px'>as of {escape(asof)}</td></tr>"
    if not rows_html:
        return ""
    return f"<div style='{HEAD}'>MARKETS · 지표</div><div style='{CARD}'><table style='width:100%;font-size:14px'>{rows_html}</table></div>"


def render_calendar(data):
    cal = data.get("calendar")
    if cal is None:
        return ""
    if cal:
        lines = "".join(
            f"<tr><td style='padding:3px 8px 3px 0;white-space:nowrap;color:#6b7280'>{w:%m/%d %H:%M}</td>"
            f"<td style='padding:3px 8px 3px 0'><b>{escape(it['country'])}</b></td>"
            f"<td style='padding:3px 0'>{escape(it['title'])}"
            f"{'<br><span style=font-size:12px;color:#6b7280>forecast ' + escape(it['forecast']) + ' · prev ' + escape(it['previous']) + '</span>' if it.get('forecast') or it.get('previous') else ''}</td></tr>"
            for w, it in cal
        )
    else:
        lines = "<tr><td style='color:#6b7280'>No high-impact releases in the next 3 days.</td></tr>"
    return (f"<div style='{HEAD}'>CALENDAR · 경제 일정 (3일, KST, 고영향)</div>"
            f"<div style='{CARD}'><table style='font-size:14px'>{lines}</table></div>")


def render_earnings(data):
    """EARNINGS · big US companies reporting in the next two sessions (top of the email, in place of the podcasts)."""
    days = [(us, rows) for us, rows in data.get("earnings") or [] if rows]
    if not days:
        return ""
    card = "background:#fff;border:1px solid #e3e6ea;border-radius:10px;padding:12px 16px;margin:0 0 10px"
    head = "font-size:12px;font-weight:700;letter-spacing:.06em;color:#6b7280;margin:0 0 6px"
    blocks = ""
    for us, rows in days:
        lines = "".join(
            f"<tr><td style='padding:4px 10px 4px 0;vertical-align:top;white-space:nowrap'>"
            f"<a style='color:#111;text-decoration:none;font-weight:700' href='https://www.nasdaq.com/market-activity/stocks/{escape(sym.lower())}/earnings'>{escape(sym)}</a></td>"
            f"<td style='padding:4px 0'>{escape(name)}<br><span style='font-size:12px;color:#6b7280'>{escape(when)}"
            f"{' · EPS 예상 ' + escape(eps) if eps else ''} · 시총 ${cap / 1e9:,.0f}B</span></td></tr>"
            for sym, name, when, eps, cap in rows
        )
        blocks += (f"<div style='font-size:13px;font-weight:700;margin:6px 0 2px'>{us.month}/{us.day} ({WEEK_KO[us.weekday()]}) 미국</div>"
                   f"<table style='width:100%;font-size:14px;border-collapse:collapse'>{lines}</table>")
    return (f"<div style='{head}'>EARNINGS · 미국 주요 기업 실적 발표</div><div style='{card}'>{blocks}"
            "<div style='font-size:11px;color:#9ca3af;margin-top:6px'>시가총액 $100B 이상, 날짜는 미국 기준</div></div>")
