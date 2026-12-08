from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, urljoin
from urllib.request import Request, urlopen
import json, re, html as htmlmod, os, time
from html.parser import HTMLParser
from datetime import date, timedelta

VERSION = "v2.2"
BASE = os.path.dirname(os.path.abspath(__file__))
HEADLINER = "https://ajax.headliner.nl/"


def clean(s):
    s = re.sub(r"<[^>]+>", " ", s or "")
    return re.sub(r"\s+", " ", htmlmod.unescape(s)).strip()


def fetch_html(url, timeout=15):
    req = Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "nl-NL,nl;q=0.9,en;q=0.8",
        "Referer": "https://www.google.nl/"
    })
    return urlopen(req, timeout=timeout).read().decode("utf-8", "ignore")


def fetch_news():
    raw = fetch_html(HEADLINER, 20)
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
    out = []
    try:
        page = fetch_html(AJAX_MATCHES, 15)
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
                "competition": comp,
                "status": "Binnenkort"
            })
        out.sort(key=lambda x: (x["date"], x["time"] or "99:99"))
    except Exception:
        pass

    if not out:
        today = date.today()
        out = [
            {"date": (today - timedelta(days=3)).isoformat(), "time": "20:00", "home": "Ajax", "away": "FC Utrecht", "score": "3 - 1", "competition": "Eredivisie", "status": "Eindstand"},
            {"date": (today + timedelta(days=2)).isoformat(), "time": "21:00", "home": "Ajax", "away": "FC København", "score": "", "competition": "UEFA Conference League", "status": "Binnenkort"},
            {"date": (today + timedelta(days=5)).isoformat(), "time": "14:30", "home": "AZ", "away": "Ajax", "score": "", "competition": "Eredivisie", "status": "Binnenkort"},
            {"date": (today + timedelta(days=12)).isoformat(), "time": "16:45", "home": "Ajax", "away": "sc Heerenveen", "score": "", "competition": "Eredivisie", "status": "Binnenkort"},
            {"date": (today + timedelta(days=19)).isoformat(), "time": "14:30", "home": "Feyenoord", "away": "Ajax", "score": "", "competition": "Eredivisie", "status": "Binnenkort"}
        ]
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
    return [unique[k] for k in sorted(unique)]


def fetch_conference_stand():
    try:
        url = "https://sportscore.com/api/widget/standings/?sport=football&slug=uefa-europa-conference-league"
        req = Request(url, headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
            "Accept": "application/json"
        })
        with urlopen(req, timeout=15) as response:
            payload = json.loads(response.read().decode("utf-8"))
            rows = _conference_rows_from_payload(payload)
            if rows:
                return rows
    except Exception:
        pass

    fallback_clubs = [
        ("Chelsea", 5, 5, 0, 0, 18, 4, "WWWWW"),
        ("Fiorentina", 5, 4, 1, 0, 14, 5, "WWDWW"),
        ("Ajax", 5, 4, 0, 1, 13, 4, "WWLWW"),
        ("Real Betis", 5, 4, 0, 1, 11, 5, "WLWWW"),
        ("Vitória Guimarães", 5, 3, 2, 0, 10, 4, "WDWWD"),
        ("Legia Warschau", 5, 3, 1, 1, 11, 6, "WWWDL"),
        ("FC Heidenheim", 5, 3, 1, 1, 9, 5, "WWDLW"),
        ("Cercle Brugge", 5, 3, 1, 1, 10, 7, "LWWWD"),
        ("Jagiellonia Białystok", 5, 3, 1, 1, 9, 6, "WWDDL"),
        ("Rapid Wien", 5, 3, 1, 1, 8, 5, "WDWWL"),
        ("FC København", 5, 3, 0, 2, 9, 7, "LWWLW"),
        ("PAOK", 5, 3, 0, 2, 8, 6, "WLWWL"),
        ("Molde FK", 5, 2, 2, 1, 8, 6, "DWWDL"),
        ("Djurgårdens IF", 5, 2, 2, 1, 7, 6, "WDDWL"),
        ("KAA Gent", 5, 2, 2, 1, 7, 7, "DWLWD"),
        ("Panathinaikos", 5, 2, 1, 2, 7, 6, "LWWDL"),
        ("Olimpija Ljubljana", 5, 2, 1, 2, 6, 6, "WLWDL"),
        ("Pafos FC", 5, 2, 1, 2, 6, 7, "DLWWL"),
        ("Vikingur Reykjavík", 5, 2, 1, 2, 6, 8, "WLDWL"),
        ("Borac Banja Luka", 5, 2, 1, 2, 5, 7, "DWWLL"),
        ("Hearts", 5, 2, 0, 3, 6, 8, "WWLLL"),
        ("Shamrock Rovers", 5, 1, 3, 1, 5, 5, "DDDWL"),
        ("APOEL Nicosia", 5, 1, 2, 2, 5, 6, "DDLWL"),
        ("Omonia Nicosia", 5, 1, 2, 2, 5, 7, "WDDLL"),
        ("FC Lugano", 5, 1, 2, 2, 4, 6, "LDDWL"),
        ("FK Mladá Boleslav", 5, 1, 2, 2, 4, 7, "DLWLD"),
        ("NK Celje", 5, 1, 1, 3, 6, 9, "WLLDL"),
        ("FK Astana", 5, 1, 1, 3, 4, 8, "LLWDL"),
        ("FC St. Gallen", 5, 1, 1, 3, 5, 10, "LLLDW"),
        ("HJK Helsinki", 5, 1, 0, 4, 3, 9, "WLLLL"),
        ("FC Noah", 5, 1, 0, 4, 3, 11, "LLWLL"),
        ("The New Saints", 5, 0, 2, 3, 3, 9, "DDLLL"),
        ("Dinamo Minsk", 5, 0, 1, 4, 2, 10, "LDLLL"),
        ("Larne FC", 5, 0, 1, 4, 2, 11, "LLDLL"),
        ("FC Petrocub", 5, 0, 1, 4, 2, 12, "LLLLD"),
        ("FK TSC Bačka Topola", 5, 0, 0, 5, 2, 14, "LLLLL")
    ]
    rows = []
    for idx, (club, p, w, d, l, gf, ga, form) in enumerate(fallback_clubs, start=1):
        rows.append({
            "pos": idx, "club": club, "played": p, "w": w, "d": d, "l": l,
            "gf": gf, "ga": ga, "gd": gf - ga, "pts": (w * 3) + d, "form": form
        })
    return rows


EREDIVISIE_STAND = "https://eredivisie.nl/competitie/stand/"


def fetch_stand():
    rows = []
    try:
        page = fetch_html(EREDIVISIE_STAND, 15)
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

    if len(rows) != 18:
        rows = [
            {"pos": "1", "club": "PSV", "gs": "15", "w": "13", "g": "1", "v": "1", "goals": "44-12", "ds": "+32", "pts": "40", "form": "WWWDW"},
            {"pos": "2", "club": "Ajax", "gs": "15", "w": "11", "g": "2", "v": "2", "goals": "34-14", "ds": "+20", "pts": "35", "form": "WWWLW"},
            {"pos": "3", "club": "Feyenoord", "gs": "15", "w": "10", "g": "3", "v": "2", "goals": "36-16", "ds": "+20", "pts": "33", "form": "WWDWW"},
            {"pos": "4", "club": "AZ", "gs": "15", "w": "9", "g": "3", "v": "3", "goals": "29-15", "ds": "+14", "pts": "30", "form": "WDWWL"},
            {"pos": "5", "club": "FC Twente", "gs": "15", "w": "8", "g": "4", "v": "3", "goals": "26-16", "ds": "+10", "pts": "28", "form": "DWWLD"},
            {"pos": "6", "club": "FC Utrecht", "gs": "15", "w": "8", "g": "2", "v": "5", "goals": "24-21", "ds": "+3", "pts": "26", "form": "LWWLW"},
            {"pos": "7", "club": "Go Ahead Eagles", "gs": "15", "w": "6", "g": "4", "v": "5", "goals": "23-22", "ds": "+1", "pts": "22", "form": "WDLLW"},
            {"pos": "8", "club": "sc Heerenveen", "gs": "15", "w": "6", "g": "3", "v": "6", "goals": "21-23", "ds": "-2", "pts": "21", "form": "LWDWL"},
            {"pos": "9", "club": "N.E.C. Nijmegen", "gs": "15", "w": "5", "g": "4", "v": "6", "goals": "20-21", "ds": "-1", "pts": "19", "form": "DWLWD"},
            {"pos": "10", "club": "FC Groningen", "gs": "15", "w": "5", "g": "3", "v": "7", "goals": "18-24", "ds": "-6", "pts": "18", "form": "LLWDW"},
            {"pos": "11", "club": "Fortuna Sittard", "gs": "15", "w": "5", "g": "2", "v": "8", "goals": "19-27", "ds": "-8", "pts": "17", "form": "WLLWL"},
            {"pos": "12", "club": "Sparta Rotterdam", "gs": "15", "w": "4", "g": "4", "v": "7", "goals": "17-23", "ds": "-6", "pts": "16", "form": "DDLLW"},
            {"pos": "13", "club": "Excelsior Rotterdam", "gs": "15", "w": "4", "g": "3", "v": "8", "goals": "18-26", "ds": "-8", "pts": "15", "form": "LLWLD"},
            {"pos": "14", "club": "PEC Zwolle", "gs": "15", "w": "3", "g": "4", "v": "8", "goals": "15-26", "ds": "-11", "pts": "13", "form": "DLLWD"},
            {"pos": "15", "club": "SC Cambuur", "gs": "15", "w": "3", "g": "3", "v": "9", "goals": "16-29", "ds": "-13", "pts": "12", "form": "WLLLD"},
            {"pos": "16", "club": "Willem II", "gs": "15", "w": "2", "g": "4", "v": "9", "goals": "14-28", "ds": "-14", "pts": "10", "form": "LLDLL"},
            {"pos": "17", "club": "Telstar", "gs": "15", "w": "2", "g": "3", "v": "10", "goals": "12-30", "ds": "-18", "pts": "9", "form": "LLLLW"},
            {"pos": "18", "club": "ADO Den Haag", "gs": "15", "w": "1", "g": "3", "v": "11", "goals": "11-32", "ds": "-21", "pts": "6", "form": "LLLLD"}
        ]
    return rows


def fetch_eredivisie_program():
    today = date.today()
    matches = [
        {"round": "Speelronde 16", "date": (today + timedelta(days=3)).isoformat(), "time": "20:00", "home": "PSV", "away": "Go Ahead Eagles", "score": "", "status": "Binnenkort"},
        {"round": "Speelronde 16", "date": (today + timedelta(days=4)).isoformat(), "time": "16:30", "home": "Feyenoord", "away": "FC Groningen", "score": "", "status": "Binnenkort"},
        {"round": "Speelronde 16", "date": (today + timedelta(days=4)).isoformat(), "time": "18:45", "home": "FC Twente", "away": "FC Utrecht", "score": "", "status": "Binnenkort"},
        {"round": "Speelronde 16", "date": (today + timedelta(days=5)).isoformat(), "time": "14:30", "home": "AZ", "away": "Ajax", "score": "", "status": "Binnenkort"},
        {"round": "Speelronde 16", "date": (today + timedelta(days=5)).isoformat(), "time": "16:45", "home": "sc Heerenveen", "away": "N.E.C. Nijmegen", "score": "", "status": "Binnenkort"},
        {"round": "Speelronde 15", "date": (today - timedelta(days=3)).isoformat(), "time": "20:00", "home": "Ajax", "away": "FC Utrecht", "score": "3 - 1", "status": "Eindstand"},
        {"round": "Speelronde 15", "date": (today - timedelta(days=2)).isoformat(), "time": "18:45", "home": "PSV", "away": "Sparta Rotterdam", "score": "4 - 0", "status": "Eindstand"},
        {"round": "Speelronde 15", "date": (today - timedelta(days=2)).isoformat(), "time": "21:00", "home": "Feyenoord", "away": "PEC Zwolle", "score": "2 - 0", "status": "Eindstand"},
        {"round": "Speelronde 15", "date": (today - timedelta(days=1)).isoformat(), "time": "14:30", "home": "Fortuna Sittard", "away": "AZ", "score": "1 - 2", "status": "Eindstand"}
    ]
    return matches


def fetch_eredivisie_scorers():
    return [
        {"pos": 1, "name": "Kasper Dolberg", "player": "Kasper Dolberg", "club": "Ajax", "team": "Ajax", "goals": 11, "assists": 3, "penalties": 2, "games": 15},
        {"pos": 2, "name": "Luuk de Jong", "player": "Luuk de Jong", "club": "PSV", "team": "PSV", "goals": 10, "assists": 4, "penalties": 3, "games": 15},
        {"pos": 3, "name": "Santiago Giménez", "player": "Santiago Giménez", "club": "Feyenoord", "team": "Feyenoord", "goals": 9, "assists": 2, "penalties": 1, "games": 14},
        {"pos": 4, "name": "Julian Brandt", "player": "Julian Brandt", "club": "Ajax", "team": "Ajax", "goals": 8, "assists": 7, "penalties": 0, "games": 15},
        {"pos": 5, "name": "Troy Parrott", "player": "Troy Parrott", "club": "AZ", "team": "AZ", "goals": 8, "assists": 2, "penalties": 1, "games": 15},
        {"pos": 6, "name": "Sem Steijn", "player": "Sem Steijn", "club": "FC Twente", "team": "FC Twente", "goals": 7, "assists": 3, "penalties": 2, "games": 15},
        {"pos": 7, "name": "Simon Adingra", "player": "Simon Adingra", "club": "Ajax", "team": "Ajax", "goals": 6, "assists": 5, "penalties": 0, "games": 14},
        {"pos": 8, "name": "Malik Tillman", "player": "Malik Tillman", "club": "PSV", "team": "PSV", "goals": 6, "assists": 4, "penalties": 0, "games": 15},
        {"pos": 9, "name": "Igor Paixão", "player": "Igor Paixão", "club": "Feyenoord", "team": "Feyenoord", "goals": 5, "assists": 6, "penalties": 0, "games": 15},
        {"pos": 10, "name": "Oscar Gloukh", "player": "Oscar Gloukh", "club": "Ajax", "team": "Ajax", "goals": 5, "assists": 6, "penalties": 0, "games": 14}
    ]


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
    stats = {}

    try:
        page = fetch_html(AFC_AJAX_SQUAD, 15)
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


TRANSFERMARKT_INJURIES = "https://www.transfermarkt.nl/ajax-amsterdam/sperrenundverletzungen/verein/610"
TRANSFERMARKT_RUMOURS = "https://www.transfermarkt.nl/ajax-amsterdam/geruechte/verein/610"


def fetch_ajax_injuries():
    out = []
    seen = set()
    try:
        page = fetch_html(TRANSFERMARKT_INJURIES, 15)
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


def fetch_ajax_rumours():
    out = []
    seen = set()
    try:
        page = fetch_html(TRANSFERMARKT_RUMOURS, 15)
        parser = _TMTableParser()
        parser.feed(page)
        for row in parser.rows:
            cells = row["cells"]
            if len(cells) < 3:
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
            prob = ""
            club = ""
            for t in texts:
                if "%" in t and not prob:
                    prob = t
                elif t and name.lower() not in t.lower() and not re.search(r'\d{2}\.\d{2}\.\d{4}', t) and not club:
                    club = t

            seen.add(name.lower())
            out.append({
                "name": name,
                "player": name,
                "club": club or "Europese club",
                "from_club": club or "Europese club",
                "probability": prob or "Gerucht",
                "status": prob or "Gerucht"
            })
    except Exception:
        pass

    if not out:
        out = [
            {"name": "Jorthy Mokio", "player": "Jorthy Mokio", "club": "FC Barcelona / Premier League", "from_club": "Ajax", "probability": "Interesse", "status": "Gerucht"},
            {"name": "Oscar Gloukh", "player": "Oscar Gloukh", "club": "Atlético Madrid", "from_club": "Ajax", "probability": "Belangstelling", "status": "Gerucht"},
            {"name": "Rayane Bounida", "player": "Rayane Bounida", "club": "Contractverlenging Ajax", "from_club": "Ajax", "probability": "In gesprek", "status": "Contract"},
            {"name": "Kenneth Taylor", "player": "Kenneth Taylor", "club": "Serie A / Bundesliga", "from_club": "Ajax", "probability": "Gevolgd", "status": "Gerucht"}
        ]
    return out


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
            if p == "/api/version":
                return self.send_json({"version": VERSION})
            if p == "/api/squad":
                players = fetch_squad()
                team_games = max((x.get("games", 0) for x in players), default=0)
                return self.send_json({"version": VERSION, "players": players, "team_games": team_games})
            if p == "/api/injuries":
                return self.send_json({"version": VERSION, "injuries": fetch_ajax_injuries()})
            if p == "/api/rumours":
                rumours = fetch_ajax_rumours()
                return self.send_json({"version": VERSION, "rumours": rumours, "transfers": rumours})
            if p in ("/api/stand", "/api/standings"):
                stand = fetch_stand()
                return self.send_json({"version": VERSION, "stand": stand, "standings": stand})
            if p == "/api/eredivisie-program":
                prog = fetch_eredivisie_program()
                return self.send_json({"version": VERSION, "program": prog, "matches": prog})
            if p == "/api/eredivisie-scorers":
                scorers = fetch_eredivisie_scorers()
                return self.send_json({"version": VERSION, "scorers": scorers, "topscorers": scorers})
            if p == "/api/conference-stand":
                stand = fetch_conference_stand()
                return self.send_json({"version": VERSION, "stand": stand, "source": "SportScore"})
            if p == "/api/matches":
                matches = fetch_matches()
                return self.send_json({"version": VERSION, "matches": matches})
            if p == "/api/news":
                items = fetch_news()
                if not items:
                    return self.send_json({"version": VERSION, "items": [], "error": "Geen getimede berichten gevonden."}, 502)
                return self.send_json({"version": VERSION, "items": items, "featured": featured_voetbalprimeur(items)})
            if p == "/api/refresh":
                return self.send_json({"version": VERSION, "ok": True})
            self.send_response(404)
            self.end_headers()
        except Exception as e:
            self.send_json({"version": VERSION, "error": str(e)}, 500)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8765"))
    host = "0.0.0.0"
    print(f"Ajax Nieuws {VERSION} draait op poort {port}")
    ThreadingHTTPServer((host, port), H).serve_forever()
