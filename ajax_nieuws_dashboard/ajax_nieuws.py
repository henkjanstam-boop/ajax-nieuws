#!/usr/bin/env python3
"""
Ajax Nieuws Backend Server
Haalt live nieuws, Eredivisie-stand, programma/uitslagen, Eredivisie topscorers,
UEFA Conference League-stand, Ajax-selectie, blessures & schorsingen en
Transfermarkt-geruchten op.
"""

from http.server import HTTPServer, BaseHTTPRequestHandler
from html.parser import HTMLParser
import html as htmlmod
import json
import os
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

PORT = int(os.environ.get("PORT", 8000))
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# ═══════════════════════════════════════════════════════
# CACHE
# ═══════════════════════════════════════════════════════
_CACHE = {}


def cached(key, ttl, fn):
    now = time.time()
    entry = _CACHE.get(key)
    if entry and (now - entry["ts"]) < ttl:
        return entry["data"]
    try:
        data = fn()
        _CACHE[key] = {"ts": now, "data": data}
        return data
    except Exception:
        if entry:
            return entry["data"]
        raise


def fetch_html(url, timeout=18):
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "nl-NL,nl;q=0.9,en;q=0.8",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        charset = resp.headers.get_content_charset() or "utf-8"
        return raw.decode(charset, errors="replace")


def fetch_json(url, timeout=18):
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json,text/plain,*/*",
            "Accept-Language": "nl-NL,nl;q=0.9,en;q=0.8",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


# ═══════════════════════════════════════════════════════
# HTML PARSERS
# ═══════════════════════════════════════════════════════
class _SimpleTableParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tables = []
        self._in_table = False
        self._in_row = False
        self._in_cell = False
        self._cur_table = []
        self._cur_row = []
        self._cur_cell = []

    def handle_starttag(self, tag, attrs):
        t = tag.lower()
        if t == "table":
            self._in_table = True
            self._cur_table = []
        elif t == "tr" and self._in_table:
            self._in_row = True
            self._cur_row = []
        elif t in ("td", "th") and self._in_row:
            self._in_cell = True
            self._cur_cell = []

    def handle_endtag(self, tag):
        t = tag.lower()
        if t in ("td", "th") and self._in_cell:
            self._in_cell = False
            txt = re.sub(r"\s+", " ", "".join(self._cur_cell)).strip()
            self._cur_row.append(txt)
        elif t == "tr" and self._in_row:
            self._in_row = False
            if self._cur_row:
                self._cur_table.append(self._cur_row)
        elif t == "table" and self._in_table:
            self._in_table = False
            if self._cur_table:
                self.tables.append(self._cur_table)

    def handle_data(self, data):
        if self._in_cell:
            self._cur_cell.append(data)


class _TMTableParser(HTMLParser):
    """Bewaar ruwe HTML per cel voor Transfermarkt-tabellen."""

    def __init__(self):
        super().__init__()
        self.rows = []
        self._in_tr = False
        self._cell_depth = 0
        self._cur_cells = []
        self._cur_buf = []
        self._tr_class = ""

    def handle_starttag(self, tag, attrs):
        t = tag.lower()
        attr_dict = dict(attrs)
        if t == "tr":
            self._in_tr = True
            self._cur_cells = []
            self._tr_class = attr_dict.get("class", "")
        elif t in ("td", "th") and self._in_tr:
            if self._cell_depth == 0:
                self._cur_buf = []
            self._cell_depth += 1
        elif self._cell_depth > 0:
            attr_str = "".join(f' {k}="{htmlmod.escape(str(v))}"' for k, v in attrs if v is not None)
            self._cur_buf.append(f"<{tag}{attr_str}>")

    def handle_endtag(self, tag):
        t = tag.lower()
        if t in ("td", "th") and self._cell_depth > 0:
            self._cell_depth -= 1
            if self._cell_depth == 0:
                self._cur_cells.append("".join(self._cur_buf))
        elif t == "tr" and self._in_tr:
            self._in_tr = False
            if self._cur_cells:
                self.rows.append({"class": self._tr_class, "cells": self._cur_cells})
        elif self._cell_depth > 0:
            self._cur_buf.append(f"</{tag}>")

    def handle_data(self, data):
        if self._cell_depth > 0:
            self._cur_buf.append(htmlmod.escape(data))


def _tm_cell_text(cell_html):
    txt = re.sub(r"<[^>]+>", " ", cell_html or "")
    return re.sub(r"\s+", " ", htmlmod.unescape(txt)).strip()


def _tm_player_name(cell_html):
    m = re.search(r'class="hauptlink"[^>]*>.*?<a[^>]*>(.*?)</a>', cell_html or "", re.S | re.I)
    if m:
        return _tm_cell_text(m.group(1))
    m = re.search(r'<img[^>]+alt="([^"]+)"[^>]*class="[^"]*bilderrahmen', cell_html or "", re.I)
    if m:
        return htmlmod.unescape(m.group(1)).strip()
    return ""


def _tm_club_name(cell_html):
    m = re.search(r'<img[^>]+alt="([^"]+)"', cell_html or "", re.I)
    if m:
        alt = htmlmod.unescape(m.group(1)).strip()
        if alt and not alt.lower().startswith("flag") and len(alt) >= 2:
            return alt
    m = re.search(r'<a[^>]+title="([^"]+)"', cell_html or "", re.I)
    if m:
        return htmlmod.unescape(m.group(1)).strip()
    return "Onbekend"


def _tm_photo_url(cell_html):
    m = re.search(r'<img[^>]+(?:data-src|src)="(https://img\.a\.transfermarkt\.technology/portrait/[^"]+)"', cell_html or "", re.I)
    return m.group(1) if m else ""


# ═══════════════════════════════════════════════════════
# 1. NIEUWS (RSS FEEDS)
# ═══════════════════════════════════════════════════════
RSS_FEEDS = [
    ("Ajax Showtime", "https://www.ajaxshowtime.com/rss"),
    ("VoetbalPrimeur", "https://www.voetbalprimeur.nl/rss/club/ajax.xml"),
    ("FCUpdate", "https://www.fcupdate.nl/rss/club/ajax"),
    ("Voetbal International", "https://www.vi.nl/rss/club/ajax"),
    ("Ajax.nl", "https://www.ajax.nl/rss"),
    ("Google Nieuws", "https://news.google.com/rss/search?q=AFC+Ajax&hl=nl&gl=NL&ceid=NL:nl"),
]


def _parse_rss_time(pub_str):
    if not pub_str:
        return 0, "Vandaag"
    for fmt in (
        "%a, %d %b %Y %H:%M:%S %z",
        "%a, %d %b %Y %H:%M:%S %Z",
        "%Y-%m-%dT%H:%M:%S%z",
        "%Y-%m-%dT%H:%M:%SZ",
    ):
        try:
            dt = datetime.strptime(pub_str.strip(), fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            local_dt = dt.astimezone()
            return int(dt.timestamp()), local_dt.strftime("%H:%M")
        except Exception:
            continue
    return 0, "Recent"


def fetch_news():
    items = []
    seen_titles = set()

    for default_source, feed_url in RSS_FEEDS:
        try:
            xml_text = fetch_html(feed_url, 12)
            root = ET.fromstring(xml_text)
            for item in root.findall(".//item")[:25]:
                title = htmlmod.unescape((item.findtext("title") or "").strip())
                link = (item.findtext("link") or "").strip()
                pub = (item.findtext("pubDate") or "").strip()
                if not title or not link:
                    continue

                source = default_source
                if default_source == "Google Nieuws" and " - " in title:
                    parts = title.rsplit(" - ", 1)
                    title = parts[0].strip()
                    source = parts[1].strip() or default_source

                norm = re.sub(r"[^a-z0-9]", "", title.lower())[:55]
                if not norm or norm in seen_titles:
                    continue
                seen_titles.add(norm)

                image = ""
                enc = item.find("enclosure")
                if enc is not None and enc.attrib.get("url"):
                    image = enc.attrib["url"]
                if not image:
                    for child in item:
                        if child.tag.endswith("content") or child.tag.endswith("thumbnail"):
                            if child.attrib.get("url"):
                                image = child.attrib["url"]
                                break

                ts, hhmm = _parse_rss_time(pub)
                items.append({
                    "title": title,
                    "url": link,
                    "source": source,
                    "time": hhmm,
                    "ts": ts,
                    "image": image,
                })
        except Exception:
            continue

    items.sort(key=lambda x: x.get("ts", 0), reverse=True)
    featured = next((a for a in items if a.get("image")), items[0] if items else None)
    return {"items": items[:60], "featured": featured}


# ═══════════════════════════════════════════════════════
# 2. EREDIVISIE STAND
# ═══════════════════════════════════════════════════════
EREDIVISIE_STAND_URLS = [
    "https://eredivisie.nl/competitie/stand/",
    "https://voetbalscore.nl/stand/eredivisie",
]


def fetch_stand():
    for url in EREDIVISIE_STAND_URLS:
        try:
            page = fetch_html(url, 18)
            parser = _SimpleTableParser()
            parser.feed(page)
            for table in parser.tables:
                if len(table) < 10:
                    continue
                rows = []
                for r in table:
                    cells = [c.strip() for c in r if c.strip()]
                    if len(cells) < 7 or not re.fullmatch(r"\d{1,2}", cells[0]):
                        continue
                    pos = int(cells[0])
                    club = cells[1]
                    nums = [c for c in cells[2:] if re.fullmatch(r"[+-]?\d+", c)]
                    if len(nums) >= 6:
                        gs, w, g, v = nums[0], nums[1], nums[2], nums[3]
                        pts = nums[-1]
                        if len(nums) >= 8:
                            gf, ga, ds = nums[4], nums[5], nums[6]
                            goals = f"{gf}-{ga}"
                        else:
                            ds = nums[4]
                            goals = "0-0"
                        rows.append({
                            "pos": pos,
                            "club": club,
                            "gs": gs,
                            "w": w,
                            "g": g,
                            "v": v,
                            "goals": goals,
                            "ds": ds,
                            "pts": pts,
                        })
                if len(rows) >= 14:
                    return {"stand": rows}
        except Exception:
            continue
    return {"stand": []}


# ═══════════════════════════════════════════════════════
# 3. PROGRAMMA & UITSLAGEN (EREDIVISIE + AJAX)
# ═══════════════════════════════════════════════════════
EREDIVISIE_CLUBS = [
    "Ajax", "PSV", "Feyenoord", "AZ", "FC Utrecht", "FC Twente",
    "Go Ahead Eagles", "N.E.C.", "NEC", "sc Heerenveen", "Heerenveen",
    "FC Groningen", "Sparta Rotterdam", "Fortuna Sittard", "Heracles Almelo",
    "PEC Zwolle", "NAC Breda", "Willem II", "RKC Waalwijk", "Almere City FC",
    "FC Volendam", "SC Cambuur", "Excelsior", "Telstar", "ADO Den Haag",
]

VOETBALSCORE_PROGRAM_URL = "https://voetbalscore.nl/programma/eredivisie"
VOETBALSCORE_RESULTS_URL = "https://voetbalscore.nl/uitslagen/eredivisie"


def _parse_voetbalscore_matches(url, default_state):
    matches = []
    try:
        page = fetch_html(url, 18)
        parser = _SimpleTableParser()
        parser.feed(page)
        for table in parser.tables:
            for row in table:
                cells = [c.strip() for c in row if c.strip()]
                if len(cells) < 3:
                    continue
                date_str = ""
                time_str = ""
                score_str = ""
                teams = []
                for c in cells:
                    m_date = re.search(r"(\d{1,2})[-/](\d{1,2})[-/](\d{2,4})", c)
                    if m_date and not date_str:
                        d, m, y = m_date.groups()
                        if len(y) == 2:
                            y = "20" + y
                        date_str = f"{y}-{int(m):02d}-{int(d):02d}"
                        continue
                    m_time = re.fullmatch(r"\d{1,2}:\d{2}", c)
                    if m_time and not time_str:
                        time_str = c
                        continue
                    m_score = re.fullmatch(r"\d{1,2}\s*[-:]\s*\d{1,2}", c)
                    if m_score and not score_str:
                        score_str = re.sub(r"\s+", " ", c.replace(":", " - "))
                        continue
                    if not re.fullmatch(r"\d+", c) and len(c) >= 2:
                        teams.append(c)

                if len(teams) >= 2:
                    state = "finished" if score_str else default_state
                    matches.append({
                        "date": date_str or datetime.now().strftime("%Y-%m-%d"),
                        "time": time_str,
                        "competition": "Eredivisie",
                        "home": teams[0],
                        "away": teams[1],
                        "score": score_str,
                        "state": state,
                        "status_label": "LIVE" if state == "live" else "",
                    })
    except Exception:
        pass
    return matches


def fetch_eredivisie_program():
    upcoming = _parse_voetbalscore_matches(VOETBALSCORE_PROGRAM_URL, "upcoming")
    finished = _parse_voetbalscore_matches(VOETBALSCORE_RESULTS_URL, "finished")
    combined = finished + upcoming
    return {"matches": combined}


def fetch_ajax_matches():
    prog = cached("eredivisie_program", 300, fetch_eredivisie_program).get("matches", [])
    ajax_only = [
        m for m in prog
        if m.get("state") != "finished"
        and ("ajax" in m.get("home", "").lower() or "ajax" in m.get("away", "").lower())
    ]
    return {"matches": ajax_only[:12]}


# ═══════════════════════════════════════════════════════
# 4. TOPSCORERS EREDIVISIE
# ═══════════════════════════════════════════════════════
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

            # Sla de leeftijdskolom (cells[0..4]) over; pak pas vanaf cells[5] de statistieken
            nums = []
            for c in cells[5:]:
                t = _tm_cell_text(c).strip()
                if re.fullmatch(r"\d{1,2}", t):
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
                    "ajax": "ajax" in (club or "").lower(),
                })
    except Exception:
        pass

    # 2. Fallback: eredivisie.nl/competitie/topscorers/
    if not out:
        try:
            page = fetch_html(EREDIVISIE_SCORERS_URL, 20)
            s = htmlmod.unescape(page)
            s = re.sub(r"<(?:br|/td|/th|/tr|/div|/li|/span|/p|/a)\b[^>]*>", " | ", s, flags=re.I)
            s = re.sub(r"<[^>]+>", " ", s)
            text = re.sub(r"\s+", " ", s)

            clubs = sorted(set(EREDIVISIE_CLUBS), key=len, reverse=True)
            club_alt = "(?:" + "|".join(re.escape(c) for c in clubs) + ")"
            pat = re.compile(
                rf"([A-ZÀ-Ý][A-Za-zÀ-ÿ\'\-\.\s]{{2,32}}?)\s*\|\s*({club_alt})\s*\|\s*(\d{{1,2}})",
                re.I,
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
                        "ajax": "ajax" in club.lower(),
                    })
        except Exception:
            pass

    out.sort(key=lambda x: (-x["goals"], x["name"]))
    for i, item in enumerate(out, start=1):
        item["rank"] = i
    return {"scorers": out[:12]}


# ═══════════════════════════════════════════════════════
# 5. UEFA CONFERENCE LEAGUE STAND
# ═══════════════════════════════════════════════════════
CONFERENCE_STAND_URL = "https://www.transfermarkt.nl/uefa-conference-league/tabelle/pokalwettbewerb/UECL"


def fetch_conference_stand():
    rows = []
    try:
        page = fetch_html(CONFERENCE_STAND_URL, 20)
        parser = _TMTableParser()
        parser.feed(page)
        for row in parser.rows:
            cells = row["cells"]
            if len(cells) < 9:
                continue
            pos_txt = _tm_cell_text(cells[0]).strip().rstrip(".")
            if not re.fullmatch(r"\d{1,2}", pos_txt):
                continue
            club = _tm_club_name(cells[1])
            if not club or club == "Onbekend":
                club = _tm_cell_text(cells[2]) or _tm_cell_text(cells[1])

            nums = []
            for c in cells[2:]:
                t = _tm_cell_text(c).strip()
                if re.fullmatch(r"[+-]?\d+", t):
                    nums.append(int(t))
                elif re.fullmatch(r"\d+:\d+", t):
                    gf_s, ga_s = t.split(":")
                    nums.extend([int(gf_s), int(ga_s)])

            if len(nums) >= 7:
                rows.append({
                    "pos": int(pos_txt),
                    "club": club,
                    "played": nums[0],
                    "w": nums[1],
                    "d": nums[2],
                    "l": nums[3],
                    "gf": nums[4],
                    "ga": nums[5],
                    "gd": nums[6] if len(nums) >= 8 else (nums[4] - nums[5]),
                    "pts": nums[-1],
                    "form": [],
                })
    except Exception:
        pass
    return {"stand": rows[:36]}


# ═══════════════════════════════════════════════════════
# 6. SELECTIE & STATISTIEKEN + BLESSURES & SCHORSINGEN
# ═══════════════════════════════════════════════════════
AFC_AJAX_INFO_SQUAD = "https://www.afc-ajax.info/nl/seizoen/2026-2027/selectie"
TRANSFERMARKT_SQUAD = "https://www.transfermarkt.nl/ajax-amsterdam/kader/verein/610"
TRANSFERMARKT_INJURIES = "https://www.transfermarkt.nl/ajax-amsterdam/sperrenundverletzungen/verein/610"


def _map_position(pos_text):
    t = (pos_text or "").lower()
    if any(k in t for k in ("keeper", "doelman", "doel")):
        return "Keeper"
    if any(k in t for k in ("verdedig", "back", "centraal")):
        return "Verdediger"
    if any(k in t for k in ("middenveld", "controleur", "aanvallende midden")):
        return "Middenvelder"
    return "Aanvaller"


def fetch_squad():
    players = []
    seen = set()

    # 1. Primaire bron: AFC-Ajax.info (zoals oorspronkelijk)
    try:
        page = fetch_html(AFC_AJAX_INFO_SQUAD, 20)
        parser = _SimpleTableParser()
        parser.feed(page)
        for table in parser.tables:
            if len(table) < 5:
                continue
            headers = [c.lower() for c in table[0]]
            if not any("naam" in h or "speler" in h or "wed" in h or "duels" in h for h in headers):
                continue

            cur_pos = "Aanvaller"
            for row in table[1:]:
                cells = [c.strip() for c in row if c.strip()]
                if len(cells) == 1 and len(cells[0]) < 25:
                    cur_pos = _map_position(cells[0])
                    continue
                if len(cells) < 4:
                    continue

                num = 0
                name = ""
                if re.fullmatch(r"\d{1,2}", cells[0]):
                    num = int(cells[0])
                    name = cells[1]
                    stat_cells = cells[2:]
                else:
                    name = cells[0]
                    stat_cells = cells[1:]

                if not name or len(name) < 3 or name.lower() in seen:
                    continue

                # Controleer of er een positie in de tekstkolommen staat
                for sc in stat_cells[:2]:
                    if any(k in sc.lower() for k in ("keeper", "doel", "verdedig", "middenveld", "aanval")):
                        cur_pos = _map_position(sc)

                nums = [int(re.sub(r"[^\d]", "", c)) for c in stat_cells if re.search(r"\d", c)]
                if not nums:
                    continue

                seen.add(name.lower())
                games = nums[0] if len(nums) >= 1 else 0
                minutes = nums[1] if len(nums) >= 2 and nums[1] > 40 else 0
                goals = nums[2] if len(nums) >= 3 else (nums[1] if len(nums) >= 2 and nums[1] <= 40 else 0)
                assists = nums[3] if len(nums) >= 4 else 0
                yellow = nums[4] if len(nums) >= 5 else 0
                red = nums[5] if len(nums) >= 6 else 0

                players.append({
                    "number": num,
                    "name": name,
                    "position": cur_pos,
                    "games": games,
                    "goals": goals,
                    "assists": assists,
                    "yellow": yellow,
                    "red": red,
                    "minutes": minutes,
                })
            if len(players) >= 10:
                break
    except Exception:
        pass

    # 2. Fallback: Transfermarkt.nl selectiepagina (kader)
    if len(players) < 8:
        try:
            page = fetch_html(TRANSFERMARKT_SQUAD, 20)
            parser = _TMTableParser()
            parser.feed(page)
            for row in parser.rows:
                cells = row["cells"]
                if len(cells) < 4:
                    continue
                num_txt = _tm_cell_text(cells[0]).strip()
                if not re.fullmatch(r"\d{1,2}", num_txt):
                    continue
                name = _tm_player_name(cells[1]).strip()
                if not name or name.lower() in seen:
                    continue
                seen.add(name.lower())
                pos_raw = _tm_cell_text(cells[1]).replace(name, "").strip()
                players.append({
                    "number": int(num_txt),
                    "name": name,
                    "position": _map_position(pos_raw),
                    "games": 0,
                    "goals": 0,
                    "assists": 0,
                    "yellow": 0,
                    "red": 0,
                    "minutes": 0,
                })
        except Exception:
            pass

    team_games = max((p["games"] for p in players), default=0)
    return {"players": players, "team_games": team_games}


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

            texts = [_tm_cell_text(c).strip() for c in cells]
            details = []
            for t in texts:
                if not t or name.lower() in t.lower() or re.fullmatch(r"\d{1,2}", t):
                    continue
                # Sla positieteksten over
                if t.lower() in ("keeper", "centrale verdediger", "linksback", "rechtsback",
                                 "verdedigende middenvelder", "centrale middenvelder",
                                 "aanvallende middenvelder", "linksbuiten", "rechtsbuiten", "spits"):
                    continue
                details.append(t)

            reason = details[0] if len(details) >= 1 else "Geblesseerd / Geschorst"
            until = ""
            for d in details[1:]:
                if re.search(
                    r"\d{1,2}[./-]\d{1,2}|\b(?:jan|feb|mrt|apr|mei|jun|jul|aug|sep|okt|nov|dec|onbekend)\b",
                    d,
                    re.I,
                ):
                    until = d
                    break

            seen.add(name.lower())
            out.append({
                "name": name,
                "reason": reason,
                "until": until or "Onbekend",
            })
    except Exception:
        pass
    return out

# ═══════════════════════════════════════════════════════
# 7. TRANSFERGERUCHTEN (TRANSFERMARKT.NL)
# ═══════════════════════════════════════════════════════
TRANSFERMARKT_RUMOURS = "https://www.transfermarkt.nl/ajax-amsterdam/geruechte/verein/610"


def fetch_rumours():
    incoming = []
    outgoing = []
    seen = set()
    try:
        page = fetch_html(TRANSFERMARKT_RUMOURS, 20)
        parser = _TMTableParser()
        parser.feed(page)
        for row in parser.rows:
            cells = row["cells"]
            if len(cells) < 5:
                continue
            name = _tm_player_name(cells[0]) or _tm_player_name(cells[1])
            if not name or name.lower() in seen:
                continue
            seen.add(name.lower())

            photo = _tm_photo_url(cells[0]) or _tm_photo_url(cells[1])
            clubs = [_tm_club_name(c) for c in cells[1:5] if _tm_club_name(c) != "Onbekend"]
            other_club = next((c for c in clubs if "ajax" not in c.lower()), clubs[0] if clubs else "Onbekend")

            row_txt = " ".join(_tm_cell_text(c) for c in cells)
            market_m = re.search(r"€\s*[\d.,]+\s*(?:mln\.|k)?", row_txt, re.I)
            market = market_m.group(0) if market_m else "—"

            rate_m = re.search(r"\b(\d{1,3}\s*%)", row_txt)
            rating = rate_m.group(1) if rate_m else "—"

            is_out = any("ajax" in _tm_club_name(c).lower() for c in cells[1:3])
            item = {
                "name": name,
                "club": other_club,
                "market": market,
                "rating": rating,
                "photo": photo,
                "date": "",
                "direction": "out" if is_out else "in",
            }
            if is_out:
                outgoing.append(item)
            else:
                incoming.append(item)
    except Exception:
        pass

    return {"incoming": incoming[:15], "outgoing": outgoing[:15]}


# ═══════════════════════════════════════════════════════
# HTTP SERVER
# ═══════════════════════════════════════════════════════
class AjaxHandler(BaseHTTPRequestHandler):
    def _send_json(self, payload, status=200):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, filepath):
        try:
            with open(filepath, "rb") as f:
                body = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except FileNotFoundError:
            self.send_error(404, "index.html niet gevonden")

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path in ("/", "/index.html"):
            base_dir = os.path.dirname(os.path.abspath(__file__))
            self._send_html(os.path.join(base_dir, "index.html"))
        elif path == "/api/news":
            self._send_json(cached("news", 180, fetch_news))
        elif path == "/api/stand":
            self._send_json(cached("stand", 300, fetch_stand))
        elif path == "/api/eredivisie-program":
            self._send_json(cached("eredivisie_program", 120, fetch_eredivisie_program))
        elif path == "/api/matches":
            self._send_json(cached("matches", 300, fetch_ajax_matches))
        elif path == "/api/eredivisie-scorers":
            self._send_json(cached("eredivisie_scorers", 600, fetch_eredivisie_scorers))
        elif path == "/api/conference-stand":
            self._send_json(cached("conference_stand", 600, fetch_conference_stand))
        elif path == "/api/squad":
            self._send_json(cached("squad", 900, fetch_squad))
        elif path == "/api/injuries":
            self._send_json({"injuries": cached("injuries", 900, fetch_ajax_injuries)})
        elif path == "/api/rumours":
            self._send_json(cached("rumours", 900, fetch_rumours))
        elif path == "/health":
            self._send_json({"status": "ok"})
        else:
            self.send_error(404, "Endpoint niet gevonden")

    def log_message(self, fmt, *args):
        return


if __name__ == "__main__":
    server = HTTPServer(("0.0.0.0", PORT), AjaxHandler)
    print(f"Ajax Nieuws server gestart op poort {PORT}")
    server.serve_forever()
