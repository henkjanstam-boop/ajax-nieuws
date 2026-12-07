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


def _fetch_eredivisie_live_sportscore():
    """Haal Eredivisie-wedstrijden van deze week/weekend op incl. live scores."""
    from datetime import datetime, timedelta
    today = date.today()
    start_d = today - timedelta(days=2)
    end_d = today + timedelta(days=7)

    # Probeer SportScore widget events voor Eredivisie
    url = "https://sportscore.com/api/widget/events/?sport=football&slug=netherlands-eredivisie"
    req = Request(url, headers={
        "User-Agent": "Mozilla/5.0 (compatible; AjaxNieuwsDashboard/6.18)",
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
        raise ValueError("Geen Eredivisie-duels voor deze week gevonden")
    return out


def fetch_eredivisie_program():
    # 1. Probeer eerst live feed (incl. live scores & huidige speelronde)
    try:
        return _fetch_eredivisie_live_sportscore()
    except Exception:
        pass

    # 2. Fallback: KNVB programma gefilterd op komende week/weekend (t/m +7 dagen)
    from datetime import timedelta
    page = fetch_html(KNVB_PROGRAM, 25)
    collector = TextCollector()
    collector.feed(page)
    text = re.sub(r'\s+', ' ', htmlmod.unescape(' '.join(collector.parts)))
    months = "januari|februari|maart|april|mei|juni|juli|augustus|september|oktober|november|december"
    date_re = re.compile(r'(?i)(?:maandag|dinsdag|woensdag|donderdag|vrijdag|zaterdag|zondag)\s+\d{1,2}\s+(?:' + months + r')\s+\d{4}')
    date_hits = list(date_re.finditer(text))
    if not date_hits:
        raise ValueError("Geen datumblokken gevonden op de KNVB-programmapagina")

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
        dm = re.search(r'(\d{1,2})\s+(januari|februari|maart|april|mei|juni|juli|augustus|september|oktober|november|december)\s+(\d{4})', date_label, re.I)
        if not dm:
            continue
        d = date(
            int(dm.group(3)),
            {"januari": 1, "februari": 2, "maart": 3, "april": 4, "mei": 5, "juni": 6,
             "juli": 7, "augustus": 8, "september": 9, "oktober": 10, "november": 11, "december": 12}[dm.group(2).lower()],
            int(dm.group(1))
        )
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
    if not out:
        raise ValueError("Geen Eredivisie-wedstrijden herkend op de KNVB-programmapagina")
    return out
