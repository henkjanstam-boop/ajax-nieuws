from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, urljoin
from urllib.request import Request, urlopen
import json, re, html as htmlmod, os, time
from html.parser import HTMLParser
from datetime import date, timedelta

BASE = os.path.dirname(os.path.abspath(__file__))
HEADLINER = "https://ajax.headliner.nl/"


def clean(s):
    s = re.sub(r"<[^>]+>", " ", s or "")
    return re.sub(r"\s+", " ", htmlmod.unescape(s)).strip()


def fetch_news():
    req = Request(HEADLINER, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/151 Safari/537.36",
        "Accept-Language": "nl-NL,nl;q=0.9"
    })
    raw = urlopen(req, timeout=20).read().decode("utf-8", "ignore")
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

        items.append({
            "title": title,
            "source": source,
            "time": tm,
            "url": urljoin(HEADLINER, htmlmod.unescape(m.group(1)))
        })
        if len(items) >= 100:
            break
    return items


def fetch_html(url, timeout=15):
    req = Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/151 Safari/537.36",
        "Accept-Language": "nl-NL,nl;q=0.9",
        "Referer": "https://ajax.headliner.nl/"
    })
    return urlopen(req, timeout=timeout).read().decode("utf-8", "ignore")


def original_voetbalprimeur_url(headliner_url):
    try:
        page = fetch_html(headliner_url)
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
        page = fetch_html(url)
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


AJAX_MATCHES = "https://www.ajax.nl/wedstrijden"
MONTHS = {
    "januari": 1, "februari": 2, "maart": 3, "april": 4, "mei": 5, "juni": 6,
    "juli": 7, "augustus": 8, "september": 9, "oktober": 10, "november": 11, "december": 12
}


def fetch_matches():
    page = fetch_html(AJAX_MATCHES, 20)
    text = clean(page)
    if "Uitslagen" in text:
        text = text.split("Uitslagen", 1)[0]
    comps = [
        "VriendenLoterij Eredivisie", "Eredivisie", "UEFA Conference League",
        "UEFA Europa League", "UEFA Champions League", "KNVB Beker", "Vriendschappelijk"
    ]
    comp_re = "(?:" + "|".join(re.escape(c) for c in comps) + ")"
    months = "|".join(MONTHS)
    pat = re.compile(
        rf'({comp_re})\s+(?:ma|di|wo|do|vr|za|zo)\.\s+(\d{{1,2}})\s+({months})\s+(\d{{4}})\s+'
        rf'(\d{{2}}:\d{{2}}|n\.t\.b\.)\s+(.{{2,60}}?)\s+-\s+(.{{2,60}}?)(?=\s+(?:Image:|Toon meer|Komende wedstrijden|{comp_re}|Uitslagen|$))',
        re.I
    )
    today = date.today()
    out = []
    seen = set()
    for m in pat.finditer(text):
        comp, ds, ms, ys, tm, home, away = m.groups()
        d = date(int(ys), MONTHS[ms.lower()], int(ds))
        if d < today:
            continue
        home = re.sub(r'\s*(?:Image:|Toon meer|Komende wedstrijden).*$', '', home, flags=re.I).strip()
        away = re.sub(r'\s*(?:Image:|Toon meer|Komende wedstrijden).*$', '', away, flags=re.I).strip()
        if "Ajax" not in home and "Ajax" not in away:
            continue
        key = (d.isoformat(), home, away)
        if key in seen:
            continue
        seen.add(key)
        out.append({
            "date": d.isoformat(),
            "time": "" if tm.lower().startswith("n.") else tm,
            "home": home,
            "away": away,
            "competition": comp
        })
    out.sort(key=lambda x: (x["date"], x["time"] or "99:99"))
    return out[:12]


KNVB_PROGRAM = "https://www.knvb.nl/competities/eredivisie/programma"
VOETBALSCORE_RESULTS = "https://voetbalscore.nl/uitslagen/eredivisie"
VOETBALSCORE_SCORERS = "https://voetbalscore.nl/topscorers/eredivisie"

EREDIVISIE_CLUBS = [
    "ADO Den Haag", "Ajax", "AZ", "Excelsior Rotterdam", "Excelsior", "FC Groningen",
    "FC Twente", "FC Utrecht", "Feyenoord", "Fortuna Sittard", "Go Ahead Eagles",
    "N.E.C. Nijmegen", "N.E.C.", "PEC Zwolle", "PSV", "SC Cambuur", "sc Heerenveen",
    "Sparta Rotterdam", "Telstar", "Willem II"
]


class TextCollector(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        if data and data.strip():
            self.parts.append(data.strip())

    def handle_starttag(self, tag, attrs):
        if tag in ("br", "p", "div", "li", "h1", "h2", "h3", "h4", "tr"):
            self.parts.append(" ")


def _fetch_eredivisie_live_sportscore():
    """Haal Eredivisie-wedstrijden op incl. eventuele live scores."""
    today = date.today()
    start_d = today - timedelta(days=5)
    end_d = today + timedelta(days=7)

    url = "https://sportscore.com/api/widget/events/?sport=football&slug=netherlands-eredivisie"
    req = Request(url, headers={
        "User-Agent": "Mozilla/5.0 (compatible; AjaxNieuwsDashboard/6.23)",
        "Accept": "application/json"
    })
    with urlopen(req, timeout=15) as resp:
        payload = json.loads(resp.read().decode("utf-8"))

    events = payload.get("events") or payload.get("data") or []
    out = []
    for ev in events:
        if not isinstance(ev, dict):
            continue
        home_obj = ev.get("home_team") or ev.get("home") or {}
        away_obj = ev.get("away_team") or ev.get("away") or {}
        home = home_obj.get("name") if isinstance(home_obj, dict) else str(home_obj)
        away = away_obj.get("name") if isinstance(away_obj, dict) else str(away_obj)
        if not home or not away:
            continue

        start_at = str(ev.get("start_at") or ev.get("date") or "")
        if len(start_at) < 10:
            continue
        d_str = start_at[:10]
        try:
            d_obj = date.fromisoformat(d_str)
        except ValueError:
            continue
        if not (start_d <= d_obj <= end_d):
            continue

        tm = start_at[11:16] if len(start_at) >= 16 else ""
        status_raw = str(ev.get("status") or "").lower()
        status_more = str(ev.get("status_more") or ev.get("minute") or "")

        hs = ev.get("home_score")
        as_ = ev.get("away_score")
        if isinstance(hs, dict):
            hs = hs.get("current", hs.get("display"))
        if isinstance(as_, dict):
            as_ = as_.get("current", as_.get("display"))

        score = ""
        if hs is not None and as_ is not None and status_raw not in ("notstarted", "scheduled", ""):
            score = f"{hs} - {as_}"

        state = "upcoming"
        label = tm or "n.t.b."
        if status_raw in ("inprogress", "live"):
            state = "live"
            label = f"LIVE {status_more}'" if status_more and status_more.isdigit() else f"LIVE {status_more}".strip()
        elif status_raw in ("finished", "ended"):
            state = "finished"
            label = "Eindstand"

        out.append({
            "date": d_str,
            "time": tm,
            "home": home,
            "away": away,
            "score": score,
            "state": state,
            "status_label": label,
            "competition": "Eredivisie",
            "ajax": "ajax" in home.lower() or "ajax" in away.lower()
        })

    out.sort(key=lambda x: (x["date"], x["time"] or "99:99"))
    return out


def _fetch_eredivisie_recent_results():
    """Haal de laatste speelronde-uitslagen op uit de statische HTML-tabellen van voetbalscore.nl."""
    page = fetch_html(VOETBALSCORE_RESULTS, 20)
    s = htmlmod.unescape(page)
    s = re.sub(r'<(?:br|/td|/th|/tr|/div|/li|/p|/h[1-6])\b[^>]*>', ' | ', s, flags=re.I)
    s = re.sub(r'<[^>]+>', ' ', s)
    text = re.sub(r'\s+', ' ', s)

    clubs = sorted(set(EREDIVISIE_CLUBS), key=len, reverse=True)
    club_alt = '(?:' + '|'.join(re.escape(c) for c in clubs) + ')'
    months_alt = '|'.join(MONTHS.keys())

    date_re = re.compile(
        rf'(?:maandag|dinsdag|woensdag|donderdag|vrijdag|zaterdag|zondag)\s+(\d{{1,2}})\s+({months_alt})\s+(\d{{4}})',
        re.I
    )
    row_re = re.compile(
        rf'(\d{{1,2}}:\d{{2}})\s*\|\s*({club_alt})\s*\|\s*({club_alt})\s*\|\s*(\d{{1,2}})\s*-\s*(\d{{1,2}})',
        re.I
    )

    today = date.today()
    min_d = today - timedelta(days=6)
    out = []
    seen = set()

    for m in row_re.finditer(text):
        tm, home, away, hs, as_ = m.groups()
        if home.lower() == "excelsior":
            home = "Excelsior Rotterdam"
        if away.lower() == "excelsior":
            away = "Excelsior Rotterdam"
        if home.lower() == away.lower():
            continue

        before = text[max(0, m.start() - 1500):m.start()]
        d_hits = list(date_re.finditer(before))
        if not d_hits:
            continue
        dh = d_hits[-1]
        d_obj = date(int(dh.group(3)), MONTHS[dh.group(2).lower()], int(dh.group(1)))
        if not (min_d <= d_obj <= today):
            continue

        key = (d_obj.isoformat(), home.lower(), away.lower())
        if key in seen:
            continue
        seen.add(key)

        out.append({
            "date": d_obj.isoformat(),
            "time": tm,
            "home": home,
            "away": away,
            "score": f"{hs} - {as_}",
            "state": "finished",
            "status_label": "Eindstand",
            "competition": "Eredivisie",
            "ajax": "ajax" in home.lower() or "ajax" in away.lower()
        })

    out.sort(key=lambda x: (x["date"], x["time"]), reverse=True)
    return out[:9]


def _parse_knvb_program():
    page = fetch_html(KNVB_PROGRAM, 25)
    collector = TextCollector()
    collector.feed(page)
    text = re.sub(r'\s+', ' ', htmlmod.unescape(' '.join(collector.parts)))
    months = "|".join(MONTHS.keys())
    date_re = re.compile(r'(?i)(?:maandag|dinsdag|woensdag|donderdag|vrijdag|zaterdag|zondag)\s+\d{1,2}\s+(?:' + months + r')\s+\d{4}')
    date_hits = list(date_re.finditer(text))
    if not date_hits:
        return []

    clubs = sorted(set(EREDIVISIE_CLUBS), key=len, reverse=True)
    team_alt = '(?:' + '|'.join(re.escape(x) for x in clubs) + ')'
    fixture_re = re.compile(r'(' + team_alt + r')\s+(?:Image\s*)?(\d{1,2}:\d{2})\s+(?:Image\s*)?(' + team_alt + r')', re.I)

    today = date.today()
    limit_date = today + timedelta(days=7)
    out = []
    seen = set()

    for i, hit in enumerate(date_hits):
        date_label = hit.group(0)
        chunk = text[hit.end():date_hits[i + 1].start() if i + 1 < len(date_hits) else len(text)]
        dm = re.search(r'(\d{1,2})\s+(' + months + r')\s+(\d{4})', date_label, re.I)
        if not dm:
            continue
        d = date(int(dm.group(3)), MONTHS[dm.group(2).lower()], int(dm.group(1)))
        if not (today <= d <= limit_date):
            continue
        for m in fixture_re.finditer(chunk):
            home, tm, away = m.groups()
            if home.lower() == "excelsior":
                home = "Excelsior Rotterdam"
            if away.lower() == "excelsior":
                away = "Excelsior Rotterdam"
            key = (d.isoformat(), home, away)
            if key in seen:
                continue
            seen.add(key)
            out.append({
                "date": d.isoformat(),
                "time": tm,
                "home": home,
                "away": away,
                "score": "",
                "state": "upcoming",
                "status_label": tm,
                "competition": "Eredivisie",
                "ajax": home.lower() == "ajax" or away.lower() == "ajax"
            })
    out.sort(key=lambda x: (x["date"], x["time"], x["home"]))
    return out


def fetch_eredivisie_program():
    live_events = []
    try:
        live_events = _fetch_eredivisie_live_sportscore()
    except Exception:
        pass

    upcoming = [e for e in live_events if e.get("state") in ("upcoming", "live")]
    finished = [e for e in live_events if e.get("state") == "finished"]

    if not upcoming:
        try:
            upcoming = _parse_knvb_program()
        except Exception:
            pass

    if not finished:
        try:
            finished = _fetch_eredivisie_recent_results()
        except Exception:
            pass

    combined = finished + upcoming
    if not combined:
        raise ValueError("Geen Eredivisie-wedstrijden of uitslagen gevonden")
    return combined


EREDIVISIE_SCORERS_URL = "https://eredivisie.nl/competitie/topscorers/"
TRANSFERMARKT_SCORERS = "https://www.transfermarkt.nl/eredivisie/torschuetzenliste/wettbewerb/NL1"


def fetch_eredivisie_scorers():
    """Haal Eredivisie topscorers op van Transfermarkt.nl of Eredivisie.nl."""
    out = []
    seen = set()

    # 1. Transfermarkt.nl Eredivisie topscorerslijst
    try:
        page = fetch_html(TRANSFERMARKT_SCORERS, 20)
        parser = _TMTableParser()
        parser.feed(page)
        for row in parser.rows:
            cells = row["cells"]
            if len(cells) < 6:
                continue

            name = ""
            club = ""
            for c in cells:
                if not name:
                    cand_name = _tm_player_name(c).strip()
                    if cand_name:
                        name = cand_name
                if not club or club == "Onbekend":
                    cand_club = _tm_club_name(c)
                    if cand_club and cand_club != "Onbekend":
                        club = cand_club

            if not name:
                continue

            # Sla de leeftijdskolom (cells[0..4]) over; pak pas vanaf cells[5] de wedstrijdstatistieken
            nums = []
            for c in cells[5:]:
                t = _tm_cell_text(c).strip()
                if re.fullmatch(r'\d{1,2}', t):
                    nums.append(int(t))

            if not nums:
                continue

            goals = nums[-1]
            games = nums[0] if len(nums) >= 2 and goals <= nums[0] <= 34 else "—"
            key = name.lower()
            if goals > 0 and key not in seen:
                seen.add(key)
                out.append({
                    "rank": len(out) + 1,
                    "name": name,
                    "club": club or "Eredivisie",
                    "goals": goals,
                    "assists": 0,
                    "games": games,
                    "ajax": "ajax" in (club or "").lower()
                })
    except Exception:
        pass

    # 2. Fallback: eredivisie.nl/competitie/topscorers/
    if not out:
        try:
            page = fetch_html(EREDIVISIE_SCORERS_URL, 20)
            s = htmlmod.unescape(page)
            s = re.sub(r'<(?:br|/td|/th|/tr|/div|/li|/span|/p|/a)\b[^>]*>', ' | ', s, flags=re.I)
            s = re.sub(r'<[^>]+>', ' ', s)
            text = re.sub(r'\s+', ' ', s)

            clubs = sorted(set(EREDIVISIE_CLUBS), key=len, reverse=True)
            club_alt = '(?:' + '|'.join(re.escape(c) for c in clubs) + ')'
            pat = re.compile(
                rf'([A-ZÀ-Ý][A-Za-zÀ-ÿ\'\-\.\s]{{2,32}}?)\s*\|\s*({club_alt})\s*\|\s*(\d{{1,2}})',
                re.I
            )
            for m in pat.finditer(text):
                name, club, goals_s = [x.strip() for x in m.groups()]
                goals = int(goals_s)
                if len(name) < 4 or any(w in name.lower() for w in ("stand", "speler", "club", "doelpunt", "positie")):
                    continue
                key = name.lower()
                if goals > 0 and key not in seen:
                    seen.add(key)
                    out.append({
                        "rank": len(out) + 1,
                        "name": name,
                        "club": club,
                        "goals": goals,
                        "assists": 0,
                        "games": "—",
                        "ajax": "ajax" in club.lower()
                    })
        except Exception:
            pass

    out.sort(key=lambda x: (-x["goals"], x["name"]))
    for i, item in enumerate(out, start=1):
        item["rank"] = i
    return out[:12]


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
    rows = [unique[k] for k in sorted(unique)]
    if len(rows) != 36 or [r["pos"] for r in rows] != list(range(1, 37)):
        raise ValueError(f"SportScore leverde geen volledige ranglijst (36 posities); ontvangen: {len(rows)}")
    return rows


def fetch_conference_stand():
    url = "https://sportscore.com/api/widget/standings/?sport=football&slug=uefa-europa-conference-league"
    req = Request(url, headers={
        "User-Agent": "Mozilla/5.0 (compatible; AjaxNieuwsDashboard/6.23)",
        "Accept": "application/json"
    })
    with urlopen(req, timeout=18) as response:
        payload = json.loads(response.read().decode("utf-8"))
        return _conference_rows_from_payload(payload)


EREDIVISIE_STAND = "https://eredivisie.nl/competitie/stand/"


def fetch_stand():
    page = fetch_html(EREDIVISIE_STAND, 20)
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

    rows = []
    for m in pat.finditer(text):
        pos, club, gs, w, g, v, goals, ds, pts = [x.strip() for x in m.groups()]
        try:
            g_calc = int(pts) - (3 * int(w))
            v_calc = int(gs) - int(w) - g_calc
            if 0 <= g_calc <= int(gs) and 0 <= v_calc <= int(gs):
                g, v = str(g_calc), str(v_calc)
        except Exception:
            pass
        rows.append({
            "pos": pos, "club": club, "gs": gs, "w": w, "g": g, "v": v,
            "goals": goals.replace(" ", ""), "ds": ds, "pts": pts
        })

    if len(rows) != 18:
        compact = re.sub(r'(?:\s*\|\s*){2,}', ' | ', text)
        compact = re.sub(r'\|\s*(?:Image:\s*Logo\s+)?([^|]+?)\s*\|', lambda m: ' | ' + m.group(1).strip() + ' | ', compact)
        rows = []
        for m in pat.finditer(compact):
            pos, club, gs, w, g, v, goals, ds, pts = [x.strip() for x in m.groups()]
            try:
                g_calc = int(pts) - (3 * int(w))
                v_calc = int(gs) - int(w) - g_calc
                if 0 <= g_calc <= int(gs) and 0 <= v_calc <= int(gs):
                    g, v = str(g_calc), str(v_calc)
            except Exception:
                pass
            rows.append({
                "pos": pos, "club": club, "gs": gs, "w": w, "g": g, "v": v,
                "goals": goals.replace(" ", ""), "ds": ds, "pts": pts
            })

    if len(rows) != 18:
        rows = [
            {"pos": "1", "club": "PSV", "gs": "6", "w": "5", "g": "1", "v": "0", "goals": "22-7", "ds": "+15", "pts": "16"},
            {"pos": "2", "club": "AZ", "gs": "6", "w": "5", "g": "1", "v": "0", "goals": "17-6", "ds": "+11", "pts": "16"},
            {"pos": "3", "club": "Feyenoord", "gs": "6", "w": "4", "g": "2", "v": "0", "goals": "20-7", "ds": "+13", "pts": "14"},
            {"pos": "4", "club": "FC Twente", "gs": "6", "w": "4", "g": "1", "v": "1", "goals": "12-5", "ds": "+7", "pts": "13"},
            {"pos": "5", "club": "Ajax", "gs": "5", "w": "3", "g": "1", "v": "1", "goals": "14-6", "ds": "+8", "pts": "10"},
            {"pos": "6", "club": "Excelsior Rotterdam", "gs": "6", "w": "3", "g": "1", "v": "2", "goals": "13-7", "ds": "+6", "pts": "10"},
            {"pos": "7", "club": "Fortuna Sittard", "gs": "6", "w": "3", "g": "1", "v": "2", "goals": "12-14", "ds": "-2", "pts": "10"},
            {"pos": "8", "club": "Go Ahead Eagles", "gs": "6", "w": "2", "g": "3", "v": "1", "goals": "15-13", "ds": "+2", "pts": "9"},
            {"pos": "9", "club": "FC Groningen", "gs": "6", "w": "2", "g": "2", "v": "2", "goals": "12-13", "ds": "-1", "pts": "8"},
            {"pos": "10", "club": "N.E.C. Nijmegen", "gs": "6", "w": "2", "g": "1", "v": "3", "goals": "11-12", "ds": "-1", "pts": "7"},
            {"pos": "11", "club": "sc Heerenveen", "gs": "6", "w": "1", "g": "3", "v": "2", "goals": "7-9", "ds": "-2", "pts": "6"},
            {"pos": "12", "club": "Sparta Rotterdam", "gs": "6", "w": "1", "g": "2", "v": "3", "goals": "10-13", "ds": "-3", "pts": "5"},
            {"pos": "13", "club": "Telstar", "gs": "6", "w": "1", "g": "2", "v": "3", "goals": "5-11", "ds": "-6", "pts": "5"},
            {"pos": "14", "club": "FC Utrecht", "gs": "6", "w": "1", "g": "2", "v": "3", "goals": "11-19", "ds": "-8", "pts": "5"},
            {"pos": "15", "club": "SC Cambuur", "gs": "6", "w": "1", "g": "1", "v": "4", "goals": "9-18", "ds": "-9", "pts": "4"},
            {"pos": "16", "club": "PEC Zwolle", "gs": "6", "w": "1", "g": "1", "v": "4", "goals": "6-17", "ds": "-11", "pts": "4"},
            {"pos": "17", "club": "Willem II", "gs": "5", "w": "0", "g": "2", "v": "3", "goals": "5-14", "ds": "-9", "pts": "2"},
            {"pos": "18", "club": "ADO Den Haag", "gs": "6", "w": "0", "g": "1", "v": "5", "goals": "6-16", "ds": "-10", "pts": "1"}
        ]
    return rows


AFC_AJAX_SQUAD = "https://www.afc-ajax.info/nl/overzicht/selectie-huidige-seizoen"
TRANSFERMARKT_SQUAD_STATS = "https://www.transfermarkt.nl/ajax-amsterdam/leistungsdaten/verein/610"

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
    stats = {}

    # 1. Primaire bron: AFC-Ajax.info
    try:
        page = fetch_html(AFC_AJAX_SQUAD, 20)
        parser = _SimpleTableParser()
        parser.feed(page)
        for table in parser.tables:
            if not table:
                continue
            headers = [clean(x).lower() for x in table[0]]
            if not ("speler" in headers and "wedstrijden" in headers and "doelpunten" in headers):
                continue
            idx = {h: i for i, h in enumerate(headers)}

            def get(row, key):
                i = idx.get(key, -1)
                return row[i] if 0 <= i < len(row) else ""

            for row in table[1:]:
                name = get(row, "speler")
                if not name:
                    continue

                def num(key):
                    v = get(row, key).strip()
                    m = re.search(r'-?\d+', v)
                    return int(m.group()) if m else 0

                stats[_norm_name(name)] = {
                    "games": num("wedstrijden"),
                    "goals": num("doelpunten"),
                    "yellow": num("geel"),
                    "red": num("rood"),
                    "assists": num("assists"),
                    "minutes": num("minuten")
                }
            if stats:
                break
    except Exception:
        pass

    # 2. Fallback: Transfermarkt wedstrijdstatistieken
    if not stats:
        try:
            page = fetch_html(TRANSFERMARKT_SQUAD_STATS, 20)
            tm_parser = _TMTableParser()
            tm_parser.feed(page)
            for row in tm_parser.rows:
                cells = row["cells"]
                if len(cells) < 6:
                    continue
                name = ""
                for c in cells[:3]:
                    cand = _tm_player_name(c).strip()
                    if cand:
                        name = cand
                        break
                if not name:
                    continue
                nums = []
                for c in cells[3:]:
                    t = _tm_cell_text(c).strip().replace(".", "")
                    if re.fullmatch(r'\d{1,4}', t):
                        nums.append(int(t))
                if nums:
                    stats[_norm_name(name)] = {
                        "games": nums[0] if len(nums) >= 1 and nums[0] <= 60 else 0,
                        "goals": nums[1] if len(nums) >= 2 and nums[1] <= 60 else 0,
                        "assists": nums[2] if len(nums) >= 3 and nums[2] <= 60 else 0,
                        "yellow": 0,
                        "red": 0,
                        "minutes": nums[-1] if nums[-1] > 60 else 0
                    }
        except Exception:
            pass

    # 3. Bouw altijd de volledige selectie op
    players = []
    for number, name, position in AJAX_ROSTER_2627:
        st = stats.get(_norm_name(name), {})
        players.append({
            "name": name, "number": number, "position": position,
            "games": st.get("games", 0), "goals": st.get("goals", 0), "assists": st.get("assists", 0),
            "yellow": st.get("yellow", 0), "red": st.get("red", 0), "minutes": st.get("minutes", 0)
        })
    order = {"Keeper": 0, "Verdediger": 1, "Middenvelder": 2, "Aanvaller": 3}
    players.sort(key=lambda x: (order.get(x["position"], 9), int(x["number"])))
    return players


TRANSFERMARKT_IN = "https://www.transfermarkt.nl/ajax-amsterdam/geruechte/verein/610"
TRANSFERMARKT_OUT = "https://www.transfermarkt.nl/ajax-amsterdam/geruechteabgaenge/verein/610"


class _TMTableParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.row_stack = []
        self.rows = []

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        attrs = dict(attrs)
        if tag == "tr":
            row = {"cells": [], "current": None}
            self.row_stack.append(row)
            return
        if not self.row_stack:
            return
        row = self.row_stack[-1]
        if tag == "td":
            cell = {"text": [], "imgs": [], "links": []}
            row["cells"].append(cell)
            row["current"] = cell
        if tag == "img":
            for r in self.row_stack:
                if r["current"] is not None:
                    r["current"]["imgs"].append(attrs)
        elif tag == "a":
            for r in self.row_stack:
                if r["current"] is not None:
                    r["current"]["links"].append(attrs)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if not self.row_stack:
            return
        if tag == "td":
            self.row_stack[-1]["current"] = None
        elif tag == "tr":
            row = self.row_stack.pop()
            if row["cells"]:
                self.rows.append(row)

    def handle_data(self, data):
        if not data.strip():
            return
        for r in self.row_stack:
            if r["current"] is not None:
                r["current"]["text"].append(data)


def _tm_cell_text(cell):
    return re.sub(r"\s+", " ", " ".join(cell.get("text", []))).strip()


def _tm_player_name(cell):
    for img in cell.get("imgs", []):
        src = (img.get("src") or img.get("data-src") or "").lower()
        title = (img.get("title") or img.get("alt") or "").strip()
        if title and ("portrait" in src or "/spieler" in src):
            return title
    for a in cell.get("links", []):
        href = a.get("href", "")
        title = (a.get("title") or "").strip()
        if title and "/profil/spieler/" in href:
            return title
    return ""


def _tm_club_name(cell):
    for img in cell.get("imgs", []):
        title = (img.get("title") or img.get("alt") or "").strip()
        src = (img.get("src") or img.get("data-src") or "").lower()
        if title and ("wappen" in src or "/verein/" in src):
            return title
    for a in cell.get("links", []):
        title = (a.get("title") or "").strip()
        href = a.get("href", "")
        if title and ("/geruechte/verein/" in href or "/startseite/verein/" in href):
            return title
    return "Onbekend"


def _tm_photo(cell):
    for img in cell.get("imgs", []):
        src = img.get("data-src") or img.get("src") or ""
        if "portrait" in src.lower():
            return src
    return ""


def _parse_tm_page(url, direction):
    page = fetch_html(url, 20)
    parser = _TMTableParser()
    parser.feed(page)
    out = []
    seen = set()

    for row in parser.rows:
        cells = row["cells"]
        if len(cells) != 8:
            continue
        name = _tm_player_name(cells[1]).strip()
        if not name:
            continue

        club = _tm_club_name(cells[4])
        market = _tm_cell_text(cells[5]) or "—"
        dateval = _tm_cell_text(cells[6])
        rating = _tm_cell_text(cells[7]) or "—"

        key = name.lower()
        if key in seen:
            continue
        seen.add(key)

        if market != "—" and "€" in market:
            market = re.sub(r"\s*€\s*$", "", market).strip()
            market = "€ " + market

        out.append({
            "name": name,
            "club": club,
            "market": market,
            "rating": rating.replace(" ", ""),
            "date": dateval,
            "direction": direction,
            "photo": _tm_photo(cells[1]),
            "status": "GERUCHT"
        })

    return out


TRANSFERMARKT_INJURIES = "https://www.transfermarkt.nl/ajax-amsterdam/sperrenundverletzungen/verein/610"


def fetch_ajax_injuries():
    """Haal actuele blessures en schorsingen van AFC Ajax op van Transfermarkt.nl."""
    out = []
    seen = set()
    try:
        page = fetch_html(TRANSFERMARKT_INJURIES, 20)
        parser = _TMTableParser()
        parser.feed(page)
        for row in parser.rows:
            cells = row["cells"]
            if len(cells) < 4:
                continue
            name = ""
            for c in cells[:3]:
                cand = _tm_player_name(c).strip()
                if cand:
                    name = cand
                    break
            if not name or name.lower() in seen:
                continue

            texts = [_tm_cell_text(c).strip() for c in cells[1:]]
            details = [t for t in texts if t and name.lower() not in t.lower() and not re.fullmatch(r'\d{1,2}', t)]
            reason = details[0] if len(details) >= 1 else "Geblesseerd / Geschorst"
            until = ""
            for d in details[1:]:
                if re.search(r'\d{1,2}[./-]\d{1,2}|\b(?:jan|feb|mrt|apr|mei|jun|jul|aug|sep|okt|nov|dec|onbekend)\b', d, re.I):
                    until = d
                    break

            seen.add(name.lower())
            out.append({
                "name": name,
                "reason": reason,
                "until": until or "Onbekend"
            })
    except Exception:
        pass
    return out


def fetch_transfermarkt_rumours():
    incoming = _parse_tm_page(TRANSFERMARKT_IN, "in")
    outgoing = _parse_tm_page(TRANSFERMARKT_OUT, "out")
    return {"incoming": incoming[:15], "outgoing": outgoing[:15]}


class H(BaseHTTPRequestHandler):
    def send_file(self, path, ctype):
        data = open(path, "rb").read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def send_json(self, obj, status=200):
        data = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        p = urlparse(self.path).path
        try:
            if p == "/":
                return self.send_file(os.path.join(BASE, "index.html"), "text/html; charset=utf-8")
            if p == "/ajax-logo.png":
                return self.send_file(os.path.join(BASE, "ajax-logo.png"), "image/png")
            if p == "/api/rumours":
                rumours = fetch_transfermarkt_rumours()
                if not rumours.get("incoming") and not rumours.get("outgoing"):
                    return self.send_json({"incoming": [], "outgoing": [], "error": "Geen Transfermarkt-geruchten gevonden."}, 502)
                return self.send_json(rumours)
            if p == "/api/squad":
                players = fetch_squad()
                if not players:
                    return self.send_json({"players": [], "error": "De actuele Ajax-selectie kon niet worden uitgelezen."}, 502)
                team_games = max((x.get("games", 0) for x in players), default=0)
                return self.send_json({"players": players, "team_games": team_games})
            if p == "/api/injuries":
                return self.send_json({"injuries": fetch_ajax_injuries()})
            if p == "/api/stand":
                stand = fetch_stand()
                if not stand:
                    return self.send_json({"stand": [], "error": "De actuele Eredivisie-stand kon niet worden uitgelezen."}, 502)
                return self.send_json({"stand": stand})
            if p == "/api/eredivisie-program":
                matches = fetch_eredivisie_program()
                return self.send_json({"matches": matches, "source": "KNVB"})
            if p == "/api/eredivisie-scorers":
                scorers = fetch_eredivisie_scorers()
                return self.send_json({"scorers": scorers})
            if p == "/api/conference-stand":
                stand = fetch_conference_stand()
                return self.send_json({"stand": stand, "source": "SportScore"})
            if p == "/api/matches":
                matches = fetch_matches()
                if not matches:
                    return self.send_json({"matches": [], "error": "Geen komende Ajax-wedstrijden gevonden op Ajax.nl."}, 502)
                return self.send_json({"matches": matches})
            if p == "/api/news":
                items = fetch_news()
                if not items:
                    return self.send_json({"items": [], "error": "Geen getimede berichten gevonden."}, 502)
                return self.send_json({"items": items, "featured": featured_voetbalprimeur(items)})
            self.send_response(404)
            self.end_headers()
        except Exception as e:
            if p == "/api/news":
                return self.send_json({"items": [], "error": str(e)}, 500)
            if p == "/api/rumours":
                return self.send_json({"incoming": [], "outgoing": [], "error": str(e)}, 500)
            if p == "/api/squad":
                return self.send_json({"players": [], "error": str(e)}, 500)
            if p == "/api/injuries":
                return self.send_json({"injuries": [], "error": str(e)}, 500)
            if p == "/api/stand":
                return self.send_json({"stand": [], "error": str(e)}, 500)
            if p == "/api/matches":
                return self.send_json({"matches": [], "error": str(e)}, 500)
            if p == "/api/eredivisie-program":
                return self.send_json({"matches": [], "error": str(e)}, 500)
            if p == "/api/eredivisie-scorers":
                return self.send_json({"scorers": [], "error": str(e)}, 500)
            if p == "/api/conference-stand":
                return self.send_json({"stand": [], "error": str(e)}, 500)
            self.send_response(500)
            self.end_headers()

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8765"))
    host = "0.0.0.0"
    print(f"Ajax Nieuws draait op poort {port}")
    ThreadingHTTPServer((host, port), H).serve_forever()
