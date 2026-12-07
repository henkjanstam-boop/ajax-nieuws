def _fetch_eredivisie_live_sportscore():
    """Haal Eredivisie-wedstrijden van afgelopen weekend t/m komend weekend op incl. live scores."""
    today = date.today()
    start_d = today - timedelta(days=5)
    end_d = today + timedelta(days=7)

    url = "https://sportscore.com/api/widget/events/?sport=football&slug=netherlands-eredivisie"
    req = Request(url, headers={
        "User-Agent": "Mozilla/5.0 (compatible; AjaxNieuwsDashboard/6.19)",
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
    if not out:
        raise ValueError("Geen Eredivisie-duels voor deze periode gevonden")
    return out


def _parse_knvb_list(url, mode="program"):
    """Parse KNVB programma- of uitslagenpagina als fallback."""
    page = fetch_html(url, 25)
    collector = TextCollector()
    collector.feed(page)
    text = re.sub(r'\s+', ' ', htmlmod.unescape(' '.join(collector.parts)))
    months = "januari|februari|maart|april|mei|juni|juli|augustus|september|oktober|november|december"
    date_re = re.compile(r'(?i)(?:maandag|dinsdag|woensdag|donderdag|vrijdag|zaterdag|zondag)\s+\d{1,2}\s+(?:' + months + r')\s+\d{4}')
    date_hits = list(date_re.finditer(text))
    if not date_hits:
        return []

    clubs = sorted(set(EREDIVISIE_CLUBS), key=len, reverse=True)
    team_alt = '(?:' + '|'.join(re.escape(x) for x in clubs) + ')'
    if mode == "results":
        fixture_re = re.compile(r'(' + team_alt + r')\s+(?:Image\s*)?(\d{1,2}\s*-\s*\d{1,2})\s+(?:Image\s*)?(' + team_alt + r')', re.I)
    else:
        fixture_re = re.compile(r'(' + team_alt + r')\s+(?:Image\s*)?(\d{1,2}:\d{2})\s+(?:Image\s*)?(' + team_alt + r')', re.I)

    today = date.today()
    min_date = today - timedelta(days=5) if mode == "results" else today
    max_date = today if mode == "results" else today + timedelta(days=7)

    out = []
    seen = set()
    for i, hit in enumerate(date_hits):
        date_label = hit.group(0)
        chunk = text[hit.end():date_hits[i + 1].start() if i + 1 < len(date_hits) else len(text)]
        dm = re.search(r'(\d{1,2})\s+(januari|februari|maart|april|mei|juni|juli|augustus|september|oktober|november|december)\s+(\d{4})', date_label, re.I)
        if not dm:
            continue
        d = date(int(dm.group(3)), MONTHS[dm.group(2).lower()], int(dm.group(1)))
        if not (min_date <= d <= max_date):
            continue
        for m in fixture_re.finditer(chunk):
            home, val, away = m.groups()
            if home.lower() == "excelsior":
                home = "Excelsior Rotterdam"
            if away.lower() == "excelsior":
                away = "Excelsior Rotterdam"
            key = (d.isoformat(), home, away)
            if key in seen:
                continue
            seen.add(key)
            val_clean = re.sub(r'\s+', ' ', val).strip()
            out.append({
                "date": d.isoformat(),
                "time": "" if mode == "results" else val_clean,
                "home": home,
                "away": away,
                "score": val_clean if mode == "results" else "",
                "state": "finished" if mode == "results" else "upcoming",
                "status_label": "Eindstand" if mode == "results" else val_clean,
                "competition": "Eredivisie",
                "ajax": home.lower() == "ajax" or away.lower() == "ajax"
            })
    return out


def fetch_eredivisie_program():
    try:
        return _fetch_eredivisie_live_sportscore()
    except Exception:
        pass

    results = _parse_knvb_list(KNVB_RESULTS, mode="results")
    upcoming = _parse_knvb_list(KNVB_PROGRAM, mode="program")
    combined = results + upcoming
    combined.sort(key=lambda x: (x["date"], x["time"] or "99:99"))
    if not combined:
        raise ValueError("Geen Eredivisie-wedstrijden herkend")
    return combined
