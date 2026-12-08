from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, urljoin
from urllib.request import Request, urlopen
from concurrent.futures import ThreadPoolExecutor, as_completed
import json, re, html as htmlmod, os, time
from html.parser import HTMLParser
from datetime import date, datetime, timezone, timedelta

VERSION = "v3.3"
BASE = os.path.dirname(os.path.abspath(__file__))
HEADLINER = "https://ajax.headliner.nl/"

_CACHE = {}
CACHE_TTL = 300  # 5 minuten cache


def _cached(key, fn, ttl=CACHE_TTL):
    now = time.time()
    hit = _CACHE.get(key)
    if hit and (now - hit[0]) < ttl:
        return hit[1]
    val = fn()
    if val:
        _CACHE[key] = (now, val)
    return val


def clean(s):
    s = re.sub(r"<[^>]+>", " ", s or "")
    return re.sub(r"\s+", " ", htmlmod.unescape(s)).strip()


def fetch_html(url, timeout=8):
    req = Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/json,*/*;q=0.8",
        "Accept-Language": "nl-NL,nl;q=0.9,en;q=0.8",
        "Referer": "https://www.google.nl/"
    })
    return urlopen(req, timeout=timeout).read().decode("utf-8", "ignore")


def _fetch_many(urls, timeout=6):
    results = {}
    with ThreadPoolExecutor(max_workers=min(6, max(1, len(urls)))) as ex:
        fut_map = {ex.submit(fetch_html, u, timeout): u for u in urls}
        for fut in as_completed(fut_map):
            u = fut_map[fut]
            try:
                results[u] = fut.result()
            except Exception:
                results[u] = ""
    return results


def fetch_news():
    raw = fetch_html(HEADLINER, 12)
    items = []
    seen = set()
    anchors = re.compile(r'<a\b[^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', re.I | re.S)

    for m in anchors.finditer(raw):
        title = clean(m.group(2))
        if len(title) < 18 or len(title) > 240:
            continue

        before = clean(raw[max(0, m.start() - 1000):m.start()])
        stamps = re.findall(r'\b\d{2}-\d{2}-\d{2}\s*\((\d{2}:\d{2})\)', before)
        if not stamps:
            continue
        tm = stamps[-1]

        key = re.sub(r"\W+", "", title.lower())[:150]
        if key in seen:
            continue
        seen.add(key)

        after = clean(raw[m.end():min(len(raw), m.end() + 300)])
        sm = re.search(r'\(([^()]{2,55})\)', after)
        source = sm.group(1).strip() if sm else "Headliner"
        if re.fullmatch(r'\d{1,2}:\d{2}', source):
            source = "Headliner"

        low = title.lower()
        cat = "nieuws"
        if any(w in low for w in ("transfer", "gerucht", "miljoen", "contract", "huur", "overstap", "belangstelling")):
            cat = "transfer"
        elif any(w in low for w in ("jong ajax", "keuken kampioen")):
            cat = "jong"
        elif any(w in low for w in ("ajax vrouwen", "vrouwen eredivisie")):
            cat = "vrouwen"
        elif any(w in low for w in ("o19", "o18", "o17", "jeugd", "youth league", "de toekomst")):
            cat = "jeugd"
        elif any(w in low for w in ("opstelling", "wedstrijd", "samenvatting", "doelpunt", "eredivisie", "conference league", "beker")):
            cat = "wedstrijd"

        items.append({
            "title": title,
            "source": source,
            "time": tm,
            "category": cat,
            "url": urljoin(HEADLINER, htmlmod.unescape(m.group(1)))
        })
        if len(items) >= 100:
            break
    return items


def original_voetbalprimeur_url(headliner_url):
    try:
        page = fetch_html(headliner_url, 6)
        m = re.search(
            r'href=["\'](https?://(?:www\.)?voetbalprimeur\.nl/[^"\']+)["\']',
            page, re.I
        )
        if m:
            return htmlmod.unescape(m.group(1))

        m = re.search(
            r'(https?://(?:www\.)?voetbalprimeur\.nl/(?:nieuws|videos?)/[^"\'<>\s&]+)',
            htmlmod.unescape(page), re.I
        )
        if m:
            return m.group(1)
    except Exception:
        pass
    return ""


def og_image(url):
    try:
        page = fetch_html(url, 6)
        patterns = [
            r'<meta[^>]+property=["\']og:image(?::secure_url)?["\'][^>]+content=["\']([^"\']+)',
            r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image(?::secure_url)?["\']',
            r'<meta[^>]+name=["\']twitter:image(?::src)?["\'][^>]+content=["\']([^"\']+)',
            r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']twitter:image(?::src)?["\']'
        ]
        for pat in patterns:
            m = re.search(pat, page, re.I)
            if m:
                return urljoin(url, htmlmod.unescape(m.group(1)))
    except Exception:
        pass
    return ""


def article_image(url):
    original = original_voetbalprimeur_url(url)
    if not original:
        original = url
    return og_image(original), original


def featured_voetbalprimeur(items):
    for item in items:
        if "voetbalprimeur" in (item.get("source") or "").lower():
            featured = dict(item)
            image, original = article_image(featured["url"])
            featured["image"] = image
            if original and "voetbalprimeur.nl" in original.lower():
                featured["url"] = original
            return featured
    return None


MONTHS = {
    "januari": 1, "jan": 1, "februari": 2, "feb": 2, "maart": 3, "mrt": 3,
    "april": 4, "apr": 4, "mei": 5, "juni": 6, "jun": 6, "juli": 7, "jul": 7,
    "augustus": 8, "aug": 8, "september": 9, "sep": 9, "oktober": 10, "okt": 10,
    "november": 11, "nov": 11, "december": 12, "dec": 12
}

EREDIVISIE_CLUBS = [
    "ADO Den Haag", "Ajax", "AZ", "Excelsior Rotterdam", "Excelsior", "FC Groningen",
    "FC Twente", "FC Utrecht", "Feyenoord", "Fortuna Sittard", "Go Ahead Eagles",
    "N.E.C. Nijmegen", "NEC", "PEC Zwolle", "PSV", "SC Cambuur", "sc Heerenveen",
    "Heerenveen", "Sparta Rotterdam", "Sparta", "SC Telstar", "Telstar", "Willem II"
]


def _normalize_club(name):
    n = clean(name)
    low = n.lower()
    mapping = {
        "ajax amsterdam": "Ajax",
        "afc ajax": "Ajax",
        "psv eindhoven": "PSV",
        "feyenoord rotterdam": "Feyenoord",
        "az alkmaar": "AZ",
        "nec nijmegen": "N.E.C. Nijmegen",
        "n.e.c. nijmegen": "N.E.C. Nijmegen",
        "n.e.c.": "N.E.C. Nijmegen",
        "nec": "N.E.C. Nijmegen",
        "sc heerenveen": "sc Heerenveen",
        "heerenveen": "sc Heerenveen",
        "sparta": "Sparta Rotterdam",
        "sparta rotterdam": "Sparta Rotterdam",
        "excelsior": "Excelsior Rotterdam",
        "excelsior rotterdam": "Excelsior Rotterdam",
        "sc telstar": "Telstar",
        "telstar": "Telstar",
        "willem ii tilburg": "Willem II",
        "pec zwolle": "PEC Zwolle",
        "go ahead eagles": "Go Ahead Eagles",
        "fortuna sittard": "Fortuna Sittard",
        "fc utrecht": "FC Utrecht",
        "fc twente": "FC Twente",
        "fc groningen": "FC Groningen",
        "ado den haag": "ADO Den Haag",
        "sc cambuur": "SC Cambuur",
    }
    if low in mapping:
        return mapping[low]
    for c in EREDIVISIE_CLUBS:
        if c.lower() == low:
            return mapping.get(c.lower(), c)
    return n


def _extract_kickoff_time(text):
    if not text:
        return ""
    ampm = re.search(r'\b(1[0-2]|0?[1-9])[:.]([0-5]\d)\s*(AM|PM)\b', text, re.I)
    if ampm:
        hh = int(ampm.group(1))
        mm = int(ampm.group(2))
        mer = ampm.group(3).upper()
        if mer == "PM" and hh != 12:
            hh += 12
        elif mer == "AM" and hh == 12:
            hh = 0
        if 11 <= hh <= 23:
            return f"{hh:02d}:{mm:02d}"

    t24 = re.search(r'\b(1[1-9]|2[0-3])[:.](00|15|30|45)\b', text)
    if t24:
        return f"{int(t24.group(1)):02d}:{t24.group(2)}"
    return ""


def _parse_single_date(text, default_year=None):
    if not text:
        return ""
    if re.search(r'\d{1,2}[./-]\d{1,2}[./-]\d{2,4}\s*[-–]\s*\d{1,2}[./-]\d{1,2}[./-]\d{2,4}', text):
        return ""
    yr_fallback = default_year or date.today().year
    dm_num = re.search(r'\b(\d{1,2})[./-](\d{1,2})(?:[./-](\d{2,4}))?\b', text)
    if dm_num:
        dd, mm, yy = dm_num.groups()
        if not yy:
            if "-" in dm_num.group(0):
                return ""
            yr = yr_fallback
        else:
            yr = int(f"20{yy}") if len(yy) == 2 else int(yy)
        try:
            return date(yr, int(mm), int(dd)).isoformat()
        except ValueError:
            return ""
    dm_txt = re.search(r'\b(\d{1,2})\s+(' + "|".join(MONTHS.keys()) + r')(?:\s+(\d{4}))?\b', text, re.I)
    if dm_txt:
        dd, ms, yy = dm_txt.groups()
        yr = int(yy) if yy else yr_fallback
        try:
            return date(yr, MONTHS[ms.lower()], int(dd)).isoformat()
        except ValueError:
            return ""
    return ""


def _parse_tm_html(page):
    matches = []
    seen = set()
    if not page:
        return matches
    parser = _TMTableParser()
    parser.feed(page)

    current_date = ""
    last_time = ""

    for row in parser.rows:
        cells = row["cells"]
        if not cells:
            continue
        texts = [_tm_cell_text(c) for c in cells if _tm_cell_text(c)]
        joined = " | ".join(texts)

        clubs_in_row = []
        for c in cells:
            for a in c.get("links", []):
                href = a.get("href", "")
                if "/verein/" in href:
                    cand = (a.get("title") or "").strip()
                    if not cand:
                        for img in c.get("imgs", []):
                            src = (img.get("src") or "").lower()
                            if "flaggen" not in src:
                                cand = (img.get("alt") or img.get("title") or "").strip()
                                if cand:
                                    break
                    if cand:
                        norm = _normalize_club(cand)
                        if norm not in clubs_in_row:
                            clubs_in_row.append(norm)

        if len(clubs_in_row) < 2:
            for t in texts:
                for c in EREDIVISIE_CLUBS:
                    if c.lower() == t.lower():
                        norm = _normalize_club(c)
                        if norm not in clubs_in_row:
                            clubs_in_row.append(norm)

        row_date = ""
        for c in cells:
            cand_date = _parse_single_date(_tm_cell_text(c))
            if cand_date:
                row_date = cand_date
                break
        if row_date and (len(clubs_in_row) >= 2 or len(texts) <= 3):
            current_date = row_date

        row_time = _extract_kickoff_time(joined)
        if row_time and len(clubs_in_row) >= 2:
            last_time = row_time

        if len(clubs_in_row) >= 2 and clubs_in_row[0] != clubs_in_row[1]:
            home, away = clubs_in_row[0], clubs_in_row[1]
            score_str = ""
            home_score = None
            away_score = None
            time_str = row_time

            for c in cells:
                ct = re.sub(r'\s*uur\s*$', '', _tm_cell_text(c), flags=re.I).strip()
                if not ct:
                    continue
                if re.fullmatch(r'\d{1,2}\s*[:.\-]\s*\d{1,2}', ct):
                    a_num, b_num = [int(x) for x in re.split(r'[:.\-]', ct)]
                    is_kickoff = (a_num >= 11 and b_num in (0, 15, 30, 45))
                    if is_kickoff:
                        time_str = f"{a_num:02d}:{b_num:02d}"
                        last_time = time_str
                    elif a_num <= 12 and b_num <= 12:
                        score_str = f"{a_num} - {b_num}"
                        home_score = a_num
                        away_score = b_num

            if not score_str and not time_str and last_time:
                time_str = last_time

            key = (home.lower(), away.lower())
            if key in seen:
                continue
            seen.add(key)

            state = "finished" if score_str else "upcoming"
            matches.append({
                "date": current_date,
                "time": time_str,
                "kickoff": time_str,
                "home": home,
                "away": away,
                "score": score_str,
                "uitslag": score_str,
                "home_score": home_score,
                "away_score": away_score,
                "competition": "Eredivisie",
                "state": state,
                "status": "Eindstand" if score_str else "Binnenkort",
                "status_label": "Eindstand" if score_str else ""
            })

    return matches


AJAX_MATCHES = "https://www.ajax.nl/wedstrijden"


def _parse_ajax_html(page):
    out = []
    if not page:
        return out
    try:
        text = clean(page)
        if "Uitslagen" in text:
            text = text.split("Uitslagen", 1)[0]
        comps = [
            "VriendenLoterij Eredivisie", "Eredivisie", "UEFA Conference League",
            "UEFA Europa League", "UEFA Champions League", "KNVB Beker", "Vriendschappelijk"
        ]
        comp_re = "(?:" + "|".join(re.escape(c) for c in comps) + ")"
        months = "|".join(k for k in MONTHS if len(k) > 3)
        pat = re.compile(
            rf'({comp_re})\s+(?:ma|di|wo|do|vr|za|zo)\.\s+(\d{{1,2}})\s+({months})\s+(\d{{4}})\s+'
            rf'(\d{{2}}:\d{{2}}|n\.t\.b\.)\s+(.{{2,60}}?)\s+-\s+(.{{2,60}}?)(?=\s+(?:Image:|Toon meer|Komende wedstrijden|{comp_re}|Uitslagen|$))',
            re.I
        )
        today = date.today()
        seen = set()
        for m in pat.finditer(text):
            comp, ds, ms, ys, tm, home, away = m.groups()
            d = date(int(ys), MONTHS[ms.lower()], int(ds))
            if d < today:
                continue
            home = _normalize_club(re.sub(r'\s*(?:Image:|Toon meer|Komende wedstrijden).*$', '', home, flags=re.I).strip())
            away = _normalize_club(re.sub(r'\s*(?:Image:|Toon meer|Komende wedstrijden).*$', '', away, flags=re.I).strip())
            if "Ajax" not in home and "Ajax" not in away:
                continue
            key = (d.isoformat(), home, away)
            if key in seen:
                continue
            seen.add(key)
            tm_clean = "" if tm.lower().startswith("n.") else tm
            out.append({
                "date": d.isoformat(),
                "time": tm_clean,
                "kickoff": tm_clean,
                "home": home,
                "away": away,
                "score": "",
                "competition": comp,
                "state": "upcoming",
                "status": "Binnenkort"
            })
        out.sort(key=lambda x: (x["date"], x["time"] or "99:99"))
    except Exception:
        pass
    return out


def _utc_to_nl(iso_str):
    """Zet ISO UTC-tijdstip (bijv. 2026-12-13T19:00Z) om naar Nederlandse tijd (CET/CEST)."""
    if not iso_str:
        return "", ""
    try:
        s = iso_str.replace("Z", "+00:00")
        dt_utc = datetime.fromisoformat(s)
        # Nederlandse tijdzone: wintertijd UTC+1, zomertijd (laatste zo mrt t/m laatste zo okt) UTC+2
        y = dt_utc.year
        dst_start = datetime(y, 3, 31 - ((datetime(y, 3, 31).weekday() + 1) % 7), 1, 0, tzinfo=timezone.utc)
        dst_end = datetime(y, 10, 31 - ((datetime(y, 10, 31).weekday() + 1) % 7), 1, 0, tzinfo=timezone.utc)
        offset = timedelta(hours=2) if dst_start <= dt_utc < dst_end else timedelta(hours=1)
        dt_nl = dt_utc + offset
        return dt_nl.date().isoformat(), dt_nl.strftime("%H:%M")
    except Exception:
        return "", ""


def _parse_espn_scoreboard(raw_json):
    """Haalt exacte Nederlandse datums, aanvangstijden en uitslagen uit ESPN Eredivisie API."""
    lookup = {}
    if not raw_json:
        return lookup
    try:
        data = json.loads(raw_json)
        for ev in data.get("events", []):
            comps = ev.get("competitions", [])
            if not comps:
                continue
            comp = comps[0]
            competitors = comp.get("competitors", [])
            if len(competitors) < 2:
                continue
            home_c = next((c for c in competitors if c.get("homeAway") == "home"), competitors[0])
            away_c = next((c for c in competitors if c.get("homeAway") == "away"), competitors[1])

            h_raw = (home_c.get("team") or {}).get("shortDisplayName") or (home_c.get("team") or {}).get("displayName") or ""
            a_raw = (away_c.get("team") or {}).get("shortDisplayName") or (away_c.get("team") or {}).get("displayName") or ""
            h = _normalize_club(h_raw)
            a = _normalize_club(a_raw)

            nl_date, nl_time = _utc_to_nl(ev.get("date") or comp.get("date") or "")
            status_obj = (comp.get("status") or {}).get("type") or {}
            state_raw = (status_obj.get("state") or "").lower()

            score_str = ""
            if state_raw in ("post", "in"):
                hs = str(home_c.get("score") or "").strip()
                aws = str(away_c.get("score") or "").strip()
                if hs.isdigit() and aws.isdigit():
                    score_str = f"{hs} - {aws}"

            st = "finished" if state_raw == "post" else ("live" if state_raw == "in" else "upcoming")
            lookup[(h.lower(), a.lower())] = {
                "date": nl_date,
                "time": nl_time,
                "score": score_str,
                "state": st,
                "status_label": status_obj.get("shortDetail") or ""
            }
    except Exception:
        pass
    return lookup


def _build_eredivisie_program():
    today = date.today()
    d_from = (today - timedelta(days=6)).strftime("%Y%m%d")
    d_to = (today + timedelta(days=10)).strftime("%Y%m%d")
    espn_url = f"https://site.api.espn.com/apis/site/v2/sports/soccer/ned.1/scoreboard?dates={d_from}-{d_to}"
    tm_main_url = "https://www.transfermarkt.nl/eredivisie/spieltag/wettbewerb/NL1"

    # Stap 1: Haal ESPN JSON, Transfermarkt en Ajax.nl tegelijk op (max 6 sec)
    pages = _fetch_many([espn_url, tm_main_url, AJAX_MATCHES], timeout=6)

    espn_lookup = _parse_espn_scoreboard(pages.get(espn_url, ""))
    all_matches = []
    seen = set()

    tm_page = pages.get(tm_main_url, "")
    for m in _parse_tm_html(tm_page):
        k = (m["home"].lower(), m["away"].lower())
        if k not in seen:
            seen.add(k)
            all_matches.append(m)

    # Stap 2: Haal indien nodig 1 aangrenzende speelronde op van Transfermarkt
    cur_round = None
    sel_block = re.search(r'<select[^>]+name=["\']spieltag["\'][^>]*>(.*?)</select>', tm_page, re.I | re.S)
    if sel_block:
        opt = re.search(r'<option[^>]+value=["\'](\d{1,2})["\'][^>]*selected', sel_block.group(1), re.I)
        if not opt:
            opt = re.search(r'<option[^>]+selected[^>]*value=["\'](\d{1,2})["\']', sel_block.group(1), re.I)
        if opt:
            cur_round = int(opt.group(1))

    saison_id = today.year if today.month >= 7 else today.year - 1
    has_results = any(m.get("score") for m in all_matches)
    extra_round = None
    if cur_round:
        if not has_results and cur_round > 1:
            extra_round = cur_round - 1
        elif cur_round < 34:
            extra_round = cur_round + 1

    if extra_round:
        try:
            rnd_url = f"https://www.transfermarkt.nl/eredivisie/spieltag/wettbewerb/NL1/plus/?saison_id={saison_id}&spieltag={extra_round}"
            rnd_page = fetch_html(rnd_url, 6)
            for m in _parse_tm_html(rnd_page):
                k = (m["home"].lower(), m["away"].lower())
                if k not in seen:
                    seen.add(k)
                    all_matches.append(m)
        except Exception:
            pass

    # Stap 3: Synchroniseer exacte Nederlandse speeldagen, aanvangstijden en live/eindstanden via ESPN
    for m in all_matches:
        hit = espn_lookup.get((m["home"].lower(), m["away"].lower()))
        if hit:
            if hit.get("date"):
                m["date"] = hit["date"]
            if hit.get("time"):
                m["time"] = hit["time"]
                m["kickoff"] = hit["time"]
            if hit.get("score"):
                m["score"] = hit["score"]
                m["uitslag"] = hit["score"]
                parts = hit["score"].split("-")
                if len(parts) == 2:
                    m["home_score"] = int(parts[0].strip())
                    m["away_score"] = int(parts[1].strip())
            if hit.get("state"):
                m["state"] = hit["state"]
                m["status"] = "Eindstand" if hit["state"] == "finished" else ("LIVE" if hit["state"] == "live" else "Binnenkort")
                if hit["state"] == "live" and hit.get("status_label"):
                    m["status_label"] = hit["status_label"]

    # Stap 4: Officiële Ajax.nl-tijd als extra borging
    ajax_official = _parse_ajax_html(pages.get(AJAX_MATCHES, ""))
    ajax_lookup = {
        (a["home"].lower(), a["away"].lower()): a
        for a in ajax_official
        if "eredivisie" in a["competition"].lower()
    }
    for m in all_matches:
        hit = ajax_lookup.get((m["home"].lower(), m["away"].lower()))
        if hit:
            if hit.get("date"):
                m["date"] = hit["date"]
            if hit.get("time"):
                m["time"] = hit["time"]
                m["kickoff"] = hit["time"]

    # Stap 5: Voorkom dat een gespeeld duel zonder datum per ongeluk een toekomstige datum krijgt
    finished_dates = sorted(m["date"] for m in all_matches if m.get("score") and m.get("date"))
    upcoming_dates = sorted(m["date"] for m in all_matches if not m.get("score") and m.get("date"))
    for m in all_matches:
        if not m.get("date"):
            if m.get("score"):
                m["date"] = finished_dates[0] if finished_dates else (today - timedelta(days=3)).isoformat()
            else:
                m["date"] = upcoming_dates[0] if upcoming_dates else today.isoformat()

    all_matches.sort(key=lambda x: (x["date"], x["time"] or "99:99"))
    return all_matches


def fetch_eredivisie_program():
    return _cached("eredivisie_program", _build_eredivisie_program, ttl=120)


def fetch_eredivisie_scorers():
    def _build():
        scorers = []
        seen = set()
        try:
            page = fetch_html("https://www.transfermarkt.nl/eredivisie/torschuetzenliste/wettbewerb/NL1", 8)
            parser = _TMTableParser()
            parser.feed(page)
            pos = 1
            for row in parser.rows:
                cells = row["cells"]
                if len(cells) < 5:
                    continue
                name = ""
                for c in cells[:4]:
                    cand = _tm_player_name(c).strip()
                    if cand:
                        name = cand
                        break
                if not name or name.lower() in seen:
                    continue

                club = ""
                for c in cells[1:]:
                    for img in c.get("imgs", []):
                        src = (img.get("src") or img.get("data-src") or "").lower()
                        if "wappen" in src:
                            alt = (img.get("alt") or img.get("title") or "").strip()
                            if alt:
                                club = _normalize_club(alt)
                                break
                    if not club:
                        for a in c.get("links", []):
                            href = a.get("href", "")
                            if "/verein/" in href:
                                title = (a.get("title") or "").strip()
                                if title:
                                    club = _normalize_club(title)
                                    break
                    if club:
                        break

                nums = []
                for c in cells[2:]:
                    t = _tm_cell_text(c)
                    if re.fullmatch(r'\d{1,2}', t):
                        nums.append(int(t))

                if not nums:
                    continue
                goals = nums[-1]
                games = nums[0] if len(nums) >= 2 else 0
                club_name = club or "Eredivisie"
                seen.add(name.lower())
                scorers.append({
                    "rank": pos,
                    "pos": pos,
                    "name": name,
                    "player": name,
                    "club": club_name,
                    "team": club_name,
                    "ajax": "ajax" in club_name.lower(),
                    "goals": goals,
                    "assists": 0,
                    "games": games
                })
                pos += 1
                if len(scorers) >= 15:
                    break
        except Exception:
            pass
        return scorers

    return _cached("eredivisie_scorers", _build, ttl=300)


def fetch_matches():
    def _build():
        try:
            page = fetch_html(AJAX_MATCHES, 8)
            out = _parse_ajax_html(page)
        except Exception:
            out = []
        if not out:
            today_iso = date.today().isoformat()
            prog = fetch_eredivisie_program()
            out = [
                m for m in prog
                if ("ajax" in m["home"].lower() or "ajax" in m["away"].lower())
                and not m.get("score") and m["date"] >= today_iso
            ]
        return out[:12]

    return _cached("ajax_matches", _build, ttl=180)


def _conference_rows_from_payload(payload):
    candidates = []
    tables = payload.get("tables", []) if isinstance(payload, dict) else []
    for table in tables if isinstance(tables, list) else []:
        if not isinstance(table, dict):
            continue
        for value in table.get("rows", []) if isinstance(table.get("rows"), list) else []:
            if not isinstance(value, dict):
                continue
            team = value.get("team")
            pos = value.get("pos")
            if not team or pos is None:
                continue
            gf = int(value.get("gf") or 0)
            ga = int(value.get("ga") or 0)
            candidates.append({
                "pos": int(pos),
                "club": str(team),
                "played": int(value.get("p") or 0),
                "w": int(value.get("w") or 0),
                "d": int(value.get("d") or 0),
                "l": int(value.get("l") or 0),
                "gf": gf,
                "ga": ga,
                "gd": int(value.get("gd", gf - ga)),
                "pts": int(value.get("pts") or 0),
                "form": re.sub(r"[^WDL]", "", str(value.get("form") or "").upper())[:5]
            })

    unique = {r["pos"]: r for r in candidates if 1 <= r["pos"] <= 36 and r["club"]}
    return [unique[k] for k in sorted(unique)]


def fetch_conference_stand():
    def _build():
        try:
            url = "https://sportscore.com/api/widget/standings/?sport=football&slug=uefa-europa-conference-league"
            req = Request(url, headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
                "Accept": "application/json"
            })
            with urlopen(req, timeout=8) as response:
                payload = json.loads(response.read().decode("utf-8"))
                rows = _conference_rows_from_payload(payload)
                if rows:
                    return rows
        except Exception:
            pass
        return []

    return _cached("conference_stand", _build, ttl=300)


EREDIVISIE_STAND = "https://eredivisie.nl/competitie/stand/"


def fetch_stand():
    def _build():
        rows = []
        try:
            page = fetch_html(EREDIVISIE_STAND, 8)
            s = htmlmod.unescape(page)
            s = re.sub(r'<(?:br|/td|/th|/tr|/div|/li|/span)\b[^>]*>', '\n', s, flags=re.I)
            s = re.sub(r'<[^>]+>', ' ', s)
            lines = [re.sub(r'\s+', ' ', line).strip() for line in s.splitlines() if line.strip()]

            clubs = [
                "ADO Den Haag", "Ajax", "AZ", "Excelsior Rotterdam", "FC Groningen", "FC Twente",
                "FC Utrecht", "Feyenoord", "Fortuna Sittard", "Go Ahead Eagles", "N.E.C. Nijmegen",
                "PEC Zwolle", "PSV", "SC Cambuur", "sc Heerenveen", "Sparta Rotterdam", "Telstar", "Willem II"
            ]

            text = ' | '.join(lines)
            anchor = text.lower().find('stand')
            if anchor >= 0:
                text = text[anchor:anchor + 30000]

            club_alt = '|'.join(re.escape(c) for c in sorted(clubs, key=len, reverse=True))
            pat = re.compile(
                rf'(?:^|\|\s*)(1[0-8]|[1-9])\s*\|\s*'
                rf'({club_alt})\s*\|\s*'
                rf'(\d{{1,2}})\s*\|\s*(\d{{1,2}})\s*\|\s*(\d{{1,2}})\s*\|\s*(\d{{1,2}})\s*\|\s*'
                rf'(\d{{1,3}}\s*-\s*\d{{1,3}})\s*\|\s*([+\-]?\d{{1,3}})\s*\|\s*(\d{{1,3}})',
                re.I
            )

            for m in pat.finditer(text):
                pos, club, gs, w, g, v, goals, ds, pts = [x.strip() for x in m.groups()]
                rows.append({
                    "pos": pos, "club": club, "gs": gs, "w": w, "g": g, "v": v,
                    "goals": goals.replace(" ", ""), "ds": ds, "pts": pts
                })
        except Exception:
            pass
        return rows

    return _cached("eredivisie_stand", _build, ttl=120)


AFC_AJAX_SQUAD = "https://www.afc-ajax.info/nl/overzicht/selectie-huidige-seizoen"

AJAX_ROSTER_2627 = [
    ("1", "Marc ter Stegen", "Keeper"), ("22", "Joeri Heerkens", "Keeper"), ("26", "Maarten Paes", "Keeper"),
    ("2", "Lucas Rosa", "Verdediger"), ("3", "Anton Gaaei", "Verdediger"), ("5", "Owen Wijndal", "Verdediger"),
    ("6", "Thilo Kehrer", "Verdediger"), ("12", "Caio Henrique", "Verdediger"), ("15", "Youri Baas", "Verdediger"),
    ("17", "Daley Blind", "Verdediger"), ("21", "Jofre Torrents", "Verdediger"), ("30", "Aaron Bouwman", "Verdediger"),
    ("36", "Dies Janse", "Verdediger"), ("57", "Jinairo Johnson", "Verdediger"),
    ("4", "Sofyan Amrabat", "Middenvelder"), ("8", "Julian Brandt", "Middenvelder"), ("10", "Oscar Gloukh", "Middenvelder"),
    ("18", "Davy Klaassen", "Middenvelder"), ("24", "Jorthy Mokio", "Middenvelder"), ("67", "Mohamed Abdalla", "Middenvelder"),
    ("68", "Abdellah Ouazane", "Middenvelder"),
    ("7", "Simon Adingra", "Aanvaller"), ("9", "Kasper Dolberg", "Aanvaller"), ("11", "Viktor Tsygankov", "Aanvaller"),
    ("20", "Oliver Edvardsen", "Aanvaller"), ("23", "Steven Berghuis", "Aanvaller"), ("38", "Marcos Leonardo", "Aanvaller"),
    ("43", "Rayane Bounida", "Aanvaller"), ("99", "Tolu Arokodare", "Aanvaller")
]


class _SimpleTableParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tables = []
        self.table = None
        self.row = None
        self.cell = None

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag == "table":
            self.table = []
        elif self.table is not None and tag == "tr":
            self.row = []
        elif self.row is not None and tag in ("th", "td"):
            self.cell = []

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in ("th", "td") and self.cell is not None:
            self.row.append(clean(" ".join(self.cell)))
            self.cell = None
        elif tag == "tr" and self.row is not None:
            if self.row:
                self.table.append(self.row)
            self.row = None
        elif tag == "table" and self.table is not None:
            self.tables.append(self.table)
            self.table = None


def _norm_name(name):
    return re.sub(r'[^a-z0-9]+', '', htmlmod.unescape(name).lower())


def fetch_squad():
    def _build():
        stats = {}
        try:
            page = fetch_html(AFC_AJAX_SQUAD, 8)
            parser = _SimpleTableParser()
            parser.feed(page)
            for table in parser.tables:
                if not table:
                    continue
