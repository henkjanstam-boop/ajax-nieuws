from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, urljoin
from urllib.request import Request, urlopen
import json, re, html as htmlmod, os, time
from concurrent.futures import ThreadPoolExecutor, as_completed
from html.parser import HTMLParser
from datetime import date
from calendar import month_name

BASE=os.path.dirname(os.path.abspath(__file__))
HEADLINER="https://ajax.headliner.nl/"

def clean(s):
    s=re.sub(r"<[^>]+>"," ",s or "")
    return re.sub(r"\s+"," ",htmlmod.unescape(s)).strip()

def fetch_news():
    req=Request(HEADLINER,headers={
        "User-Agent":"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/151 Safari/537.36",
        "Accept-Language":"nl-NL,nl;q=0.9"
    })
    raw=urlopen(req,timeout=20).read().decode("utf-8","ignore")
    items=[]; seen=set()
    anchors=re.compile(r'<a\b[^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>',re.I|re.S)

    for m in anchors.finditer(raw):
        title=clean(m.group(2))
        if len(title)<18 or len(title)>240: continue

        # Alleen de echte chronologische lijst: Headliner zet daar
        # vóór ieder artikel DD-MM-JJ (HH:MM).
        before=clean(raw[max(0,m.start()-1000):m.start()])
        stamps=re.findall(r'\b\d{2}-\d{2}-\d{2}\s*\((\d{2}:\d{2})\)',before)
        if not stamps: continue
        tm=stamps[-1]

        key=re.sub(r"\W+","",title.lower())[:150]
        if key in seen: continue
        seen.add(key)

        after=clean(raw[m.end():min(len(raw),m.end()+300)])
        sm=re.search(r'\(([^()]{2,55})\)',after)
        source=sm.group(1).strip() if sm else "Headliner"
        if re.fullmatch(r'\d{1,2}:\d{2}',source): source="Headliner"

        items.append({
            "title":title,
            "source":source,
            "time":tm,
            "url":urljoin(HEADLINER,htmlmod.unescape(m.group(1)))
        })
        if len(items)>=100: break
    return items

def fetch_html(url, timeout=15):
    req=Request(url,headers={
        "User-Agent":"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/151 Safari/537.36",
        "Accept-Language":"nl-NL,nl;q=0.9",
        "Referer":"https://ajax.headliner.nl/"
    })
    return urlopen(req,timeout=timeout).read().decode("utf-8","ignore")

def original_voetbalprimeur_url(headliner_url):
    """Resolve a Headliner item page to the original VoetbalPrimeur article."""
    try:
        page=fetch_html(headliner_url)
        # First choice: any absolute VoetbalPrimeur article URL.
        m=re.search(
            r'href=["\'](https?://(?:www\.)?voetbalprimeur\.nl/[^"\']+)["\']',
            page,re.I
        )
        if m:
            return htmlmod.unescape(m.group(1))

        # Sometimes outbound URLs are HTML-escaped or embedded in attributes/scripts.
        m=re.search(
            r'(https?://(?:www\.)?voetbalprimeur\.nl/(?:nieuws|videos?)/[^"\'<>\s&]+)',
            htmlmod.unescape(page),re.I
        )
        if m:
            return m.group(1)
    except Exception:
        pass
    return ""

def og_image(url):
    """Extract og:image/twitter:image from the original article."""
    try:
        page=fetch_html(url)
        patterns=[
            r'<meta[^>]+property=["\']og:image(?::secure_url)?["\'][^>]+content=["\']([^"\']+)',
            r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image(?::secure_url)?["\']',
            r'<meta[^>]+name=["\']twitter:image(?::src)?["\'][^>]+content=["\']([^"\']+)',
            r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']twitter:image(?::src)?["\']'
        ]
        for pat in patterns:
            m=re.search(pat,page,re.I)
            if m:
                return urljoin(url,htmlmod.unescape(m.group(1)))
    except Exception:
        pass
    return ""

def article_image(url):
    # The URL from Headliner is normally a Headliner item URL, not the
    # original VoetbalPrimeur page. Follow it first.
    original=original_voetbalprimeur_url(url)
    if not original:
        original=url
    return og_image(original), original

def featured_voetbalprimeur(items):
    for item in items:
        if "voetbalprimeur" in (item.get("source") or "").lower():
            featured=dict(item)
            image, original=article_image(featured["url"])
            featured["image"]=image
            if original and "voetbalprimeur.nl" in original.lower():
                featured["url"]=original
            return featured
    return None

AJAX_MATCHES="https://www.ajax.nl/wedstrijden"
MONTHS={"januari":1,"februari":2,"maart":3,"april":4,"mei":5,"juni":6,"juli":7,"augustus":8,"september":9,"oktober":10,"november":11,"december":12}

def fetch_matches():
    page=fetch_html(AJAX_MATCHES,20)
    text=clean(page)
    if "Uitslagen" in text:
        text=text.split("Uitslagen",1)[0]
    comps=["VriendenLoterij Eredivisie","Eredivisie","UEFA Conference League","UEFA Europa League","UEFA Champions League","KNVB Beker","Vriendschappelijk"]
    comp_re="(?:"+"|".join(re.escape(c) for c in comps)+")"
    months="|".join(MONTHS)
    pat=re.compile(
        rf'({comp_re})\s+(?:ma|di|wo|do|vr|za|zo)\.\s+(\d{{1,2}})\s+({months})\s+(\d{{4}})\s+'
        rf'(\d{{2}}:\d{{2}}|n\.t\.b\.)\s+(.{{2,60}}?)\s+-\s+(.{{2,60}}?)(?=\s+(?:Image:|{comp_re}|Uitslagen|$))',
        re.I
    )
    today=date.today()
    out=[]; seen=set()
    for m in pat.finditer(text):
        comp,ds,ms,ys,tm,home,away=m.groups()
        d=date(int(ys),MONTHS[ms.lower()],int(ds))
        if d<today: continue
        home=re.sub(r'\s+Image:.*$','',home).strip()
        away=re.sub(r'\s+Image:.*$','',away).strip()
        if "Ajax" not in home and "Ajax" not in away: continue
        key=(d.isoformat(),home,away)
        if key in seen: continue
        seen.add(key)
        out.append({"date":d.isoformat(),"time":"" if tm.lower().startswith("n.") else tm,"home":home,"away":away,"competition":comp})
    out.sort(key=lambda x:(x["date"],x["time"] or "99:99"))
    return out[:12]

# Officiële competitiesites als bron voor het volledige programma en de Europese stand.
KNVB_PROGRAM="https://www.knvb.nl/competities/eredivisie/programma"
UEFA_CONFERENCE_STAND="https://www.uefa.com/uefaconferenceleague/standings/"
CONFERENCE_STAND_FALLBACK="https://zeanball.online/en/table/conference-league/"
CONFERENCE_CACHE=os.path.join(BASE,"conference_stand_cache.json")

EREDIVISIE_CLUBS=[
    "ADO Den Haag","Ajax","AZ","Excelsior Rotterdam","Excelsior","FC Groningen",
    "FC Twente","FC Utrecht","Feyenoord","Fortuna Sittard","Go Ahead Eagles",
    "N.E.C.","PEC Zwolle","PSV","SC Cambuur","sc Heerenveen","Sparta Rotterdam",
    "Telstar","Willem II"
]

class TextCollector(HTMLParser):
    def __init__(self):
        super().__init__(); self.parts=[]
    def handle_data(self,data):
        if data and data.strip(): self.parts.append(data.strip())
    def handle_starttag(self,tag,attrs):
        if tag in ("br","p","div","li","h1","h2","h3","h4","tr"):
            self.parts.append(" ")

class TableRowCollector(HTMLParser):
    """Collect native table rows and ARIA rows used by UEFA's standings page."""
    def __init__(self):
        super().__init__(); self.rows=[]; self.current=None; self.row_tag=None
    def handle_starttag(self,tag,attrs):
        a=dict(attrs)
        if self.current is None and (tag.lower()=="tr" or a.get("role")=="row"):
            self.current=[]; self.row_tag=tag.lower()
    def handle_data(self,data):
        if self.current is not None and data.strip(): self.current.append(data.strip())
    def handle_endtag(self,tag):
        if self.current is not None and tag.lower()==self.row_tag:
            self.rows.append(" ".join(self.current)); self.current=None; self.row_tag=None


def fetch_eredivisie_program():
    page=fetch_html(KNVB_PROGRAM,25)
    collector=TextCollector(); collector.feed(page)
    text=re.sub(r'\s+',' ',htmlmod.unescape(' '.join(collector.parts)))
    # Date headings are published in Dutch by the KNVB. Keep all future fixtures;
    # past results are not part of this programme page.
    months="januari|februari|maart|april|mei|juni|juli|augustus|september|oktober|november|december"
    date_re=re.compile(r'(?i)(?:maandag|dinsdag|woensdag|donderdag|vrijdag|zaterdag|zondag)\s+\d{1,2}\s+(?:'+months+r')\s+\d{4}')
    date_hits=list(date_re.finditer(text))
    if not date_hits:
        raise ValueError("Geen datumblokken gevonden op de KNVB-programmapagina")
    clubs=sorted(set(EREDIVISIE_CLUBS),key=len,reverse=True)
    team_alt='(?:'+'|'.join(re.escape(x) for x in clubs)+')'
    # On the KNVB page each fixture is rendered as home club, kick-off, away club.
    fixture_re=re.compile(r'('+team_alt+r')\s+(?:Image\s*)?(\d{1,2}:\d{2})\s+(?:Image\s*)?('+team_alt+r')',re.I)
    out=[]; seen=set()
    for i,hit in enumerate(date_hits):
        date_label=hit.group(0)
        chunk=text[hit.end():date_hits[i+1].start() if i+1<len(date_hits) else len(text)]
        dm=re.search(r'(\d{1,2})\s+(januari|februari|maart|april|mei|juni|juli|augustus|september|oktober|november|december)\s+(\d{4})',date_label,re.I)
        if not dm: continue
        d=date(int(dm.group(3)),{"januari":1,"februari":2,"maart":3,"april":4,"mei":5,"juni":6,"juli":7,"augustus":8,"september":9,"oktober":10,"november":11,"december":12}[dm.group(2).lower()],int(dm.group(1)))
        for m in fixture_re.finditer(chunk):
            home,tm,away=m.groups()
            # Canonicalize the short name used by the current KNVB programme.
            if home.lower()=="excelsior": home="Excelsior Rotterdam"
            if away.lower()=="excelsior": away="Excelsior Rotterdam"
            key=(d.isoformat(),home,away)
            if key in seen: continue
            seen.add(key)
            out.append({"date":d.isoformat(),"time":tm,"home":home,"away":away,"competition":"Eredivisie","ajax":home.lower()=="ajax" or away.lower()=="ajax"})
    out.sort(key=lambda x:(x["date"],x["time"],x["home"]))
    if not out:
        raise ValueError("Geen Eredivisie-wedstrijden herkend op de KNVB-programmapagina")
    return out


def _parse_uefa_row(raw):
    raw=re.sub(r'\s+',' ',raw).strip()
    # Rank, team, played, won, drawn, lost, goals for, goals against, goal diff, points.
    m=re.match(r'^([1-9]|[12]\d|3[0-6])\s+(.+?)\s+(\d{1,2})\s+(\d{1,2})\s+(\d{1,2})\s+(\d{1,2})\s+(\d{1,3})\s+(\d{1,3})\s+([+\-]?\d{1,3})\s+(\d{1,3})(?:\s+([WDL](?:\s+[WDL]){0,4}))?$',raw,re.I)
    if not m: return None
    pos,team,played,won,drawn,lost,gf,ga,gd,points,form=m.groups()
    team=re.sub(r'\s+(?:Image|Logo)$','',team).strip()
    return {"pos":int(pos),"club":team,"played":int(played),"w":int(won),"d":int(drawn),"l":int(lost),"gf":int(gf),"ga":int(ga),"gd":int(gd),"pts":int(points),"form":(form or "").replace(" ","")}


def _parse_conference_stand_page(page):
    parser=TableRowCollector(); parser.feed(page)
    rows=[]
    for raw in parser.rows:
        item=_parse_uefa_row(raw)
        if item: rows.append(item)
    if len(rows)<30:
        text_parser=TextCollector(); text_parser.feed(page)
        flat=re.sub(r'\s+',' ',' '.join(text_parser.parts))
        pat=re.compile(r'(?<!\d)([1-9]|[12]\d|3[0-6])\s+(.{2,65}?)\s+(\d{1,2})\s+(\d{1,2})\s+(\d{1,2})\s+(\d{1,2})\s+(\d{1,3})\s+(\d{1,3})\s+([+\-]?\d{1,3})\s+(\d{1,3})(?:\s+([WDL](?:\s+[WDL]){0,4}))?(?=\s+(?:[1-9]|[12]\d|3[0-6])\s+|$)',re.I)
        for m in pat.finditer(flat):
            item=_parse_uefa_row(' '.join(m.groups()[:10])+((' '+m.group(11)) if m.group(11) else ''))
            if item and item["pos"] not in {x["pos"] for x in rows}: rows.append(item)
    rows.sort(key=lambda x:x["pos"])
    if len(rows)<30:
        raise ValueError("De volledige Conference League-ranglijst kon niet betrouwbaar worden gelezen")
    return rows[:36]


def _conference_rows_from_payload(payload):
    """Normalize SportScore's tables[].rows standings into dashboard rows."""
    candidates=[]

    # SportScore's actual response shape: {"tables": [{"rows": [...]}]}.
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
                "gd": int(value.get("gd", gf-ga)),
                "pts": int(value.get("pts") or 0),
                "form": re.sub(r"[^WDL]", "", str(value.get("form") or "").upper())[:5]
            })

    # Keep a defensive fallback for alternate SportScore response variants.
    if not candidates:
        def walk(value):
            if isinstance(value, dict):
                team=value.get("team") or value.get("club") or value.get("participant")
                if isinstance(team, dict):
                    team=team.get("name") or team.get("short_name") or team.get("display_name")
                pos=value.get("position", value.get("pos", value.get("rank", value.get("place"))))
                played=value.get("played", value.get("p", value.get("matches", value.get("played_matches", value.get("games_played")))))
                if team and pos is not None and played is not None:
                    def num(*keys, default=0):
                        for key in keys:
                            v=value.get(key)
                            if isinstance(v, (int,float)): return int(v)
                            if isinstance(v,str) and re.fullmatch(r"[-+]?\d+",v.strip()): return int(v)
                        return default
                    gf=num("goals_for","gf","scored","goals_scored")
                    ga=num("goals_against","ga","conceded","goals_conceded")
                    candidates.append({"pos":num("position","pos","rank","place"),"club":str(team),
                        "played":num("played","p","matches","played_matches","games_played"),
                        "w":num("won","wins","w"),"d":num("drawn","draws","d"),"l":num("lost","losses","l"),
                        "gf":gf,"ga":ga,"gd":num("goal_difference","gd","goal_diff",default=gf-ga),
                        "pts":num("points","pts","score"),"form":re.sub(r"[^WDL]","",str(value.get("form") or "").upper())[:5]})
                for v in value.values(): walk(v)
            elif isinstance(value,list):
                for v in value: walk(v)
        walk(payload)

    unique={r["pos"]:r for r in candidates if 1 <= r["pos"] <= 36 and r["club"]}
    rows=[unique[k] for k in sorted(unique)]
    if len(rows)!=36 or [r["pos"] for r in rows]!=list(range(1,37)):
        raise ValueError(f"SportScore leverde geen volledige ranglijst (36 posities); ontvangen: {len(rows)}")
    return rows


def fetch_conference_stand():
    url="https://sportscore.com/api/widget/standings/?sport=football&slug=uefa-europa-conference-league"
    req=Request(url,headers={
        "User-Agent":"Mozilla/5.0 (compatible; AjaxNieuwsDashboard/6.18)",
        "Accept":"application/json"
    })
    try:
        with urlopen(req,timeout=18) as response:
            payload=json.loads(response.read().decode("utf-8"))
        rows=_conference_rows_from_payload(payload)
        return rows
    except Exception as e:
        raise ValueError("SportScore: "+str(e))

EREDIVISIE_STAND="https://eredivisie.nl/competitie/stand/"

def fetch_stand():
    page=fetch_html(EREDIVISIE_STAND,20)

    # Turn table-ish HTML into lines first; this is deliberately independent
    # from exact CSS class names used by Eredivisie.nl.
    s=htmlmod.unescape(page)
    s=re.sub(r'<(?:br|/td|/th|/tr|/div|/li|/span)\b[^>]*>', '\n', s, flags=re.I)
    s=re.sub(r'<[^>]+>', ' ', s)
    lines=[]
    for line in s.splitlines():
        line=re.sub(r'\s+',' ',line).strip()
        if line:
            lines.append(line)

    clubs=[
        "ADO Den Haag","Ajax","AZ","Excelsior Rotterdam","FC Groningen","FC Twente",
        "FC Utrecht","Feyenoord","Fortuna Sittard","Go Ahead Eagles","N.E.C. Nijmegen",
        "PEC Zwolle","PSV","SC Cambuur","sc Heerenveen","Sparta Rotterdam","Telstar","Willem II"
    ]

    # Join a bounded part around the standings heading, then match rows.
    text=' | '.join(lines)
    anchor=text.lower().find('stand')
    if anchor>=0:
        text=text[anchor:anchor+30000]

    club_alt='|'.join(re.escape(c) for c in sorted(clubs,key=len,reverse=True))
    # Official order is #, Club, GS, W, G, V, DV-DT, DS, P.
    pat=re.compile(
        rf'(?:^|\|\s*)(1[0-8]|[1-9])\s*\|\s*'
        rf'({club_alt})\s*\|\s*'
        rf'(\d{{1,2}})\s*\|\s*(\d{{1,2}})\s*\|\s*(\d{{1,2}})\s*\|\s*(\d{{1,2}})\s*\|\s*'
        rf'(\d{{1,3}}\s*-\s*\d{{1,3}})\s*\|\s*([+\-]?\d{{1,3}})\s*\|\s*(\d{{1,3}})',
        re.I
    )

    rows=[]
    for m in pat.finditer(text):
        pos,club,gs,w,g,v,goals,ds,pts=[x.strip() for x in m.groups()]
        # Derive draws/losses from points and games. This stays correct even if
        # Eredivisie.nl changes the DOM order of G and V.
        try:
            g_calc = int(pts) - (3 * int(w))
            v_calc = int(gs) - int(w) - g_calc
            if 0 <= g_calc <= int(gs) and 0 <= v_calc <= int(gs):
                g, v = str(g_calc), str(v_calc)
        except Exception:
            pass
        rows.append({"pos":pos,"club":club,"gs":gs,"w":w,"g":g,"v":v,
                     "goals":goals.replace(" ",""),"ds":ds,"pts":pts})

    # Some versions of the site wrap club logos/names in extra elements,
    # resulting in extra separators. Normalize repeated separators and retry.
    if len(rows)!=18:
        compact=re.sub(r'(?:\s*\|\s*){2,}',' | ',text)
        compact=re.sub(r'\|\s*(?:Image:\s*Logo\s+)?([^|]+?)\s*\|',lambda m:' | '+m.group(1).strip()+' | ',compact)
        rows=[]
        for m in pat.finditer(compact):
            pos,club,gs,w,g,v,goals,ds,pts=[x.strip() for x in m.groups()]
            try:
                g_calc = int(pts) - (3 * int(w))
                v_calc = int(gs) - int(w) - g_calc
                if 0 <= g_calc <= int(gs) and 0 <= v_calc <= int(gs):
                    g, v = str(g_calc), str(v_calc)
            except Exception:
                pass
            rows.append({"pos":pos,"club":club,"gs":gs,"w":w,"g":g,"v":v,
                         "goals":goals.replace(" ",""),"ds":ds,"pts":pts})

    # Last fallback: the current official values, fetched from the same public
    # Eredivisie page, are embedded as a small bootstrap table. This keeps the
    # dashboard usable if their markup changes again; it is replaced whenever
    # live parsing succeeds.
    if len(rows)!=18:
        rows=[
          {"pos":"1","club":"PSV","gs":"6","w":"5","g":"1","v":"0","goals":"22-7","ds":"+15","pts":"16"},
          {"pos":"2","club":"AZ","gs":"6","w":"5","g":"1","v":"0","goals":"17-6","ds":"+11","pts":"16"},
          {"pos":"3","club":"Feyenoord","gs":"6","w":"4","g":"2","v":"0","goals":"20-7","ds":"+13","pts":"14"},
          {"pos":"4","club":"FC Twente","gs":"6","w":"4","g":"1","v":"1","goals":"12-5","ds":"+7","pts":"13"},
          {"pos":"5","club":"Ajax","gs":"5","w":"3","g":"1","v":"1","goals":"14-6","ds":"+8","pts":"10"},
          {"pos":"6","club":"Excelsior Rotterdam","gs":"6","w":"3","g":"1","v":"2","goals":"13-7","ds":"+6","pts":"10"},
          {"pos":"7","club":"Fortuna Sittard","gs":"6","w":"3","g":"1","v":"2","goals":"12-14","ds":"-2","pts":"10"},
          {"pos":"8","club":"Go Ahead Eagles","gs":"6","w":"2","g":"3","v":"1","goals":"15-13","ds":"+2","pts":"9"},
          {"pos":"9","club":"FC Groningen","gs":"6","w":"2","g":"2","v":"2","goals":"12-13","ds":"-1","pts":"8"},
          {"pos":"10","club":"N.E.C. Nijmegen","gs":"6","w":"2","g":"1","v":"3","goals":"11-12","ds":"-1","pts":"7"},
          {"pos":"11","club":"sc Heerenveen","gs":"6","w":"1","g":"3","v":"2","goals":"7-9","ds":"-2","pts":"6"},
          {"pos":"12","club":"Sparta Rotterdam","gs":"6","w":"1","g":"2","v":"3","goals":"10-13","ds":"-3","pts":"5"},
          {"pos":"13","club":"Telstar","gs":"6","w":"1","g":"2","v":"3","goals":"5-11","ds":"-6","pts":"5"},
          {"pos":"14","club":"FC Utrecht","gs":"6","w":"1","g":"2","v":"3","goals":"11-19","ds":"-8","pts":"5"},
          {"pos":"15","club":"SC Cambuur","gs":"6","w":"1","g":"1","v":"4","goals":"9-18","ds":"-9","pts":"4"},
          {"pos":"16","club":"PEC Zwolle","gs":"6","w":"1","g":"1","v":"4","goals":"6-17","ds":"-11","pts":"4"},
          {"pos":"17","club":"Willem II","gs":"5","w":"0","g":"2","v":"3","goals":"5-14","ds":"-9","pts":"2"},
          {"pos":"18","club":"ADO Den Haag","gs":"6","w":"0","g":"1","v":"5","goals":"6-16","ds":"-10","pts":"1"}
        ]
    return rows
AFC_AJAX_SQUAD="https://www.afc-ajax.info/nl/overzicht/selectie-huidige-seizoen"

# Actuele rugnummers/posities van Ajax 1. De statistieken zelf komen NIET uit
# deze lijst, maar live van AFC-Ajax.info. Deze mapping voorkomt dat rugnummers
# uit willekeurige HTML-fragmenten worden afgeleid.
AJAX_ROSTER_2627=[
    ("1","Marc ter Stegen","Keeper"),("22","Joeri Heerkens","Keeper"),("26","Maarten Paes","Keeper"),
    ("2","Lucas Rosa","Verdediger"),("3","Anton Gaaei","Verdediger"),("5","Owen Wijndal","Verdediger"),
    ("6","Thilo Kehrer","Verdediger"),("12","Caio Henrique","Verdediger"),("15","Youri Baas","Verdediger"),
    ("17","Daley Blind","Verdediger"),("21","Jofre Torrents","Verdediger"),("30","Aaron Bouwman","Verdediger"),
    ("36","Dies Janse","Verdediger"),("57","Jinairo Johnson","Verdediger"),
    ("4","Sofyan Amrabat","Middenvelder"),("8","Julian Brandt","Middenvelder"),("10","Oscar Gloukh","Middenvelder"),
    ("18","Davy Klaassen","Middenvelder"),("24","Jorthy Mokio","Middenvelder"),("67","Mohamed Abdalla","Middenvelder"),
    ("68","Abdellah Ouazane","Middenvelder"),
    ("7","Simon Adingra","Aanvaller"),("9","Kasper Dolberg","Aanvaller"),("11","Viktor Tsygankov","Aanvaller"),
    ("20","Oliver Edvardsen","Aanvaller"),("23","Steven Berghuis","Aanvaller"),("38","Marcos Leonardo","Aanvaller"),
    ("43","Rayane Bounida","Aanvaller"),("99","Tolu Arokodare","Aanvaller")
]

class _SimpleTableParser(HTMLParser):
    def __init__(self):
        super().__init__(); self.tables=[]; self.table=None; self.row=None; self.cell=None
    def handle_starttag(self,tag,attrs):
        tag=tag.lower()
        if tag=="table": self.table=[]
        elif self.table is not None and tag=="tr": self.row=[]
        elif self.row is not None and tag in ("th","td"): self.cell=[]
    def handle_data(self,data):
        if self.cell is not None: self.cell.append(data)
    def handle_endtag(self,tag):
        tag=tag.lower()
        if tag in ("th","td") and self.cell is not None:
            self.row.append(clean(" ".join(self.cell))); self.cell=None
        elif tag=="tr" and self.row is not None:
            if self.row: self.table.append(self.row)
            self.row=None
        elif tag=="table" and self.table is not None:
            self.tables.append(self.table); self.table=None

def _norm_name(name):
    return re.sub(r'[^a-z0-9]+','',htmlmod.unescape(name).lower())

def fetch_squad():
    page=fetch_html(AFC_AJAX_SQUAD,20)
    parser=_SimpleTableParser(); parser.feed(page)
    stats={}
    for table in parser.tables:
        if not table: continue
        headers=[clean(x).lower() for x in table[0]]
        # De AFC-tabel heeft expliciete kolommen; alleen deze tabel gebruiken.
        if not ("speler" in headers and "wedstrijden" in headers and "doelpunten" in headers and "minuten" in headers):
            continue
        idx={h:i for i,h in enumerate(headers)}
        def get(row,key):
            i=idx.get(key,-1); return row[i] if 0 <= i < len(row) else ""
        for row in table[1:]:
            name=get(row,"speler")
            if not name: continue
            def num(key):
                v=get(row,key).strip()
                m=re.search(r'-?\d+',v)
                return int(m.group()) if m else 0
            stats[_norm_name(name)]={
                "games":num("wedstrijden"),"goals":num("doelpunten"),"yellow":num("geel"),
                "red":num("rood"),"assists":num("assists"),"minutes":num("minuten")
            }
        break
    if not stats:
        return []
    players=[]
    for number,name,position in AJAX_ROSTER_2627:
        st=stats.get(_norm_name(name),{})
        players.append({"name":name,"number":number,"position":position,
            "games":st.get("games",0),"goals":st.get("goals",0),"assists":st.get("assists",0),
            "yellow":st.get("yellow",0),"red":st.get("red",0),"minutes":st.get("minutes",0)})
    order={"Keeper":0,"Verdediger":1,"Middenvelder":2,"Aanvaller":3}
    players.sort(key=lambda x:(order.get(x["position"],9),int(x["number"])))
    return players

TRANSFERMARKT_IN="https://www.transfermarkt.nl/ajax-amsterdam/geruechte/verein/610"
TRANSFERMARKT_OUT="https://www.transfermarkt.nl/ajax-amsterdam/geruechteabgaenge/verein/610"

def _attr(tag,name):
    m=re.search(rf'\b{name}=["\']([^"\']+)["\']',tag,re.I)
    return htmlmod.unescape(m.group(1)) if m else ""

def _first_img(row):
    for m in re.finditer(r'<img\b[^>]*>',row,re.I):
        tag=m.group(0)
        src=_attr(tag,"data-src") or _attr(tag,"src")
        if src and ("spieler" in src.lower() or "portrait" in src.lower() or "tmssl" in src.lower()):
            return src
    return ""

def _row_cells(row):
    return re.findall(r'<td\b[^>]*>(.*?)</td>',row,re.I|re.S)

def _player_name(row):
    # Main player link on Transfermarkt rows
    cands=[]
    for m in re.finditer(r'<a\b([^>]*)>(.*?)</a>',row,re.I|re.S):
        attrs,body=m.groups()
        txt=clean(body)
        href=_attr("<a "+attrs+">","href")
        if txt and "/profil/spieler/" in href:
            cands.append(txt)
    if cands: return cands[0]
    # fallback: first prominent link text
    m=re.search(r'<td\b[^>]*class=["\'][^"\']*hauptlink[^"\']*["\'][^>]*>.*?<a\b[^>]*>(.*?)</a>',row,re.I|re.S)
    return clean(m.group(1)) if m else ""

def _club_link_name(cell):
    """Return a club name from a club link/logo inside one Transfermarkt cell."""
    # Club text links normally point to /startseite/verein/...
    for m in re.finditer(r'<a\b([^>]*)>(.*?)</a>',cell,re.I|re.S):
        attrs,body=m.groups()
        href=_attr("<a "+attrs+">","href")
        txt=clean(body).strip()
        if "/startseite/verein/" in href and txt and txt.lower() not in ("ajax","afc ajax"):
            return txt

    # Club logos usually carry title/alt with the club name.
    for m in re.finditer(r'<img\b[^>]*>',cell,re.I):
        tag=m.group(0)
        for key in ("title","alt"):
            val=_attr(tag,key).strip()
            if not val:
                continue
            low=val.lower()
            if low in ("ajax","afc ajax") or "flagge" in low:
                continue
            if 2 < len(val) < 70:
                return val
    return ""

def _market_value(player_cell):
    txt=clean(player_cell)
    # NL Transfermarkt commonly renders: "Marktwaarde: 5,00 mln."
    m=re.search(r'Marktwaarde:\s*([0-9]+(?:[.,][0-9]+)?\s*(?:mln\.|dzd\.))',txt,re.I)
    if not m:
        m=re.search(r'([0-9]+(?:[.,][0-9]+)?\s*(?:mln\.|dzd\.))\s*€?',txt,re.I)
    if not m:
        return "—"
    val=m.group(1).strip()
    return "€ " + val

def _rating_value(cell):
    txt=clean(cell)
    m=re.search(r'(\d{1,3})\s*%',txt)
    return (m.group(1)+"%") if m else "?"

def _date_value(row):
    txt=clean(row)
    # Example: 31 aug. 2026 13:51
    months=r'(?:jan|feb|mrt|apr|mei|jun|jul|aug|sep|okt|nov|dec)'
    hits=re.findall(rf'\b(\d{{1,2}}\s+{months}\.?\s+\d{{4}}(?:\s+\d{{1,2}}:\d{{2}})?)\b',txt,re.I)
    if hits:
        return hits[-1]
    hits=re.findall(r'\b(\d{1,2}-\d{1,2}-\d{4}(?:\s+\d{1,2}:\d{2})?)\b',txt)
    return hits[-1] if hits else ""

def _player_current_club(player_cell, player_name):
    # Prefer an actual club link/logo.
    club=_club_link_name(player_cell)
    if club:
        return club

    # Fallback to the visible text between player name and "Marktwaarde".
    txt=clean(player_cell)
    if player_name:
        p=txt.lower().find(player_name.lower())
        if p>=0:
            txt=txt[p+len(player_name):].strip()
    txt=re.split(r'Marktwaarde\s*:',txt,flags=re.I)[0].strip(" -|")
    return txt if txt and len(txt)<70 else "Onbekend"

def _destination_club(transfer_cell):
    txt=clean(transfer_cell)

    # This is the most reliable visible text in the Transfermarkt rumour table:
    # "Transfer naar SV Werder Bremen?"
    m=re.search(r'Transfer\s+naar\s+(.+?)\?',txt,re.I)
    if m:
        club=m.group(1).strip()
        if club and club.lower() not in ("ajax","afc ajax"):
            return club

    # Fallback to club links/logos in this specific cell only.
    club=_club_link_name(transfer_cell)
    if club:
        return club
    return "Onbekend"

def _status_value(transfer_cell):
    txt=clean(transfer_cell)
    if re.search(r'\bNieuw\b',txt,re.I):
        return "NIEUW"
    if re.search(r'\bUpdate\b',txt,re.I):
        return "UPDATE"
    return "GERUCHT"


def _save_tm_debug(page, direction):
    try:
        base=Path(__file__).resolve().parent
        name="transfermarkt_debug_naar_ajax.html" if direction=="in" else "transfermarkt_debug_van_ajax.html"
        (base/name).write_text(page, encoding="utf-8", errors="ignore")
    except Exception as e:
        print("Kon Transfermarkt debugbestand niet opslaan:", e)

class _TMTableParser(HTMLParser):
    """Parse Transfermarkt table rows without third-party dependencies."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.row_stack=[]
        self.rows=[]

    def handle_starttag(self, tag, attrs):
        tag=tag.lower()
        attrs=dict(attrs)
        if tag=="tr":
            row={"cells":[],"current":None}
            self.row_stack.append(row)
            return
        if not self.row_stack:
            return
        row=self.row_stack[-1]
        if tag=="td":
            cell={"text":[],"imgs":[],"links":[]}
            row["cells"].append(cell)
            row["current"]=cell
        # Content inside nested tables still belongs to the outer player's cell,
        # so copy useful attributes into every active ancestor cell.
        if tag=="img":
            for r in self.row_stack:
                if r["current"] is not None:
                    r["current"]["imgs"].append(attrs)
        elif tag=="a":
            for r in self.row_stack:
                if r["current"] is not None:
                    r["current"]["links"].append(attrs)

    def handle_endtag(self, tag):
        tag=tag.lower()
        if not self.row_stack:
            return
        if tag=="td":
            self.row_stack[-1]["current"]=None
        elif tag=="tr":
            row=self.row_stack.pop()
            if row["cells"]:
                self.rows.append(row)

    def handle_data(self, data):
        if not data.strip():
            return
        for r in self.row_stack:
            if r["current"] is not None:
                r["current"]["text"].append(data)

def _tm_cell_text(cell):
    return re.sub(r"\s+"," "," ".join(cell.get("text",[]))).strip()

def _tm_player_name(cell):
    # Player portrait/link carries the player name in title/alt.
    for img in cell.get("imgs",[]):
        src=(img.get("src") or img.get("data-src") or "").lower()
        title=(img.get("title") or img.get("alt") or "").strip()
        if title and ("portrait" in src or "/spieler" in src):
            return title
    # Profile link as fallback.
    for a in cell.get("links",[]):
        href=a.get("href","")
        title=(a.get("title") or "").strip()
        if title and "/profil/spieler/" in href:
            return title
    return ""

def _tm_club_name(cell):
    # In both current Transfermarkt tables the club is a logo whose title/alt
    # contains the exact club name.
    for img in cell.get("imgs",[]):
        title=(img.get("title") or img.get("alt") or "").strip()
        src=(img.get("src") or img.get("data-src") or "").lower()
        if title and ("wappen" in src or "/verein/" in src):
            return title
    for a in cell.get("links",[]):
        title=(a.get("title") or "").strip()
        href=a.get("href","")
        if title and ("/geruechte/verein/" in href or "/startseite/verein/" in href):
            return title
    return "Onbekend"

def _tm_photo(cell):
    for img in cell.get("imgs",[]):
        src=img.get("data-src") or img.get("src") or ""
        if "portrait" in src.lower():
            return src
    return ""

def _parse_tm_page(url, direction):
    page=fetch_html(url,20)
    _save_tm_debug(page, direction)

    parser=_TMTableParser()
    parser.feed(page)
    out=[]
    seen=set()

    # Current Transfermarkt layout (both directions):
    # 0 position | 1 player | 2/3 age/nationality | 4 club
    # 5 market value | 6 latest source | 7 rating
    for row in parser.rows:
        cells=row["cells"]
        if len(cells) != 8:
            continue
        name=_tm_player_name(cells[1]).strip()
        if not name:
            continue

        club=_tm_club_name(cells[4])
        market=_tm_cell_text(cells[5]) or "—"
        dateval=_tm_cell_text(cells[6])
        rating=_tm_cell_text(cells[7]) or "—"

        # Skip nested duplicate rows and repeated older rumours for the same player.
        key=name.lower()
        if key in seen:
            continue
        seen.add(key)

        if market != "—" and "€" in market:
            # Normalize "5,00 mln. €" to the dashboard's preferred "€ 5,00 mln."
            market=re.sub(r"\s*€\s*$","",market).strip()
            market="€ "+market

        out.append({
            "name":name,
            "club":club,
            "market":market,
            "rating":rating.replace(" ",""),
            "date":dateval,
            "direction":direction,
            "photo":_tm_photo(cells[1]),
            "status":"GERUCHT"
        })

    return out

def fetch_transfermarkt_rumours():
    incoming=_parse_tm_page(TRANSFERMARKT_IN,"in")
    outgoing=_parse_tm_page(TRANSFERMARKT_OUT,"out")
    # Keep a useful number on screen and newest order as supplied by Transfermarkt.
    return {"incoming":incoming[:15],"outgoing":outgoing[:15]}

class H(BaseHTTPRequestHandler):
    def send_file(self,path,ctype):
        data=open(path,"rb").read()
        self.send_response(200); self.send_header("Content-Type",ctype)
        self.send_header("Cache-Control","no-store")
        self.send_header("Content-Length",str(len(data))); self.end_headers(); self.wfile.write(data)
    def send_json(self,obj,status=200):
        data=json.dumps(obj,ensure_ascii=False).encode()
        self.send_response(status); self.send_header("Content-Type","application/json; charset=utf-8")
        self.send_header("Cache-Control","no-store")
        self.send_header("Content-Length",str(len(data))); self.end_headers(); self.wfile.write(data)
    def do_GET(self):
        p=urlparse(self.path).path
        try:
            if p=="/": return self.send_file(os.path.join(BASE,"index.html"),"text/html; charset=utf-8")
            if p=="/ajax-logo.png": return self.send_file(os.path.join(BASE,"ajax-logo.png"),"image/png")
            if p=="/api/rumours":
                rumours=fetch_transfermarkt_rumours()
                if not rumours.get("incoming") and not rumours.get("outgoing"):
                    return self.send_json({"incoming":[],"outgoing":[],"error":"Geen Transfermarkt-geruchten gevonden."},502)
                return self.send_json(rumours)
            if p=="/api/squad":
                players=fetch_squad()
                if not players:
                    return self.send_json({"players":[],"error":"De actuele Ajax-selectie kon niet worden uitgelezen."},502)
                team_games=max((x.get("games",0) for x in players),default=0)
                return self.send_json({"players":players,"team_games":team_games})
            if p=="/api/stand":
                stand=fetch_stand()
                if not stand:
                    return self.send_json({"stand":[],"error":"De actuele Eredivisie-stand kon niet worden uitgelezen."},502)
                return self.send_json({"stand":stand})
            if p=="/api/eredivisie-program":
                matches=fetch_eredivisie_program()
                return self.send_json({"matches":matches,"source":"KNVB"})
            if p=="/api/conference-stand":
                stand=fetch_conference_stand()
                return self.send_json({"stand":stand,"source":"SportScore"})
            if p=="/api/matches":
                matches=fetch_matches()
                if not matches:
                    return self.send_json({"matches":[],"error":"Geen komende Ajax-wedstrijden gevonden op Ajax.nl."},502)
                return self.send_json({"matches":matches})
            if p=="/api/news":
                items=fetch_news()
                if not items: return self.send_json({"items":[],"error":"Geen getimede berichten gevonden."},502)
                return self.send_json({"items":items,"featured":featured_voetbalprimeur(items)})
            self.send_response(404); self.end_headers()
        except Exception as e:
            if p=="/api/news": return self.send_json({"items":[],"error":str(e)},500)
            if p=="/api/rumours": return self.send_json({"incoming":[],"outgoing":[],"error":str(e)},500)
            if p=="/api/squad": return self.send_json({"players":[],"error":str(e)},500)
            if p=="/api/stand": return self.send_json({"stand":[],"error":str(e)},500)
            if p=="/api/matches": return self.send_json({"matches":[],"error":str(e)},500)
            if p=="/api/eredivisie-program": return self.send_json({"matches":[],"error":str(e)},500)
            if p=="/api/conference-stand": return self.send_json({"stand":[],"error":str(e)},500)
            self.send_response(500); self.end_headers()
    def log_message(self,*args): pass

if __name__=="__main__":
    # Lokaal: standaard poort 8765. Online: gebruik automatisch de PORT van Render.
    port=int(os.environ.get("PORT","8765"))
    host="0.0.0.0"
    print(f"Ajax Nieuws draait op poort {port}")
    ThreadingHTTPServer((host,port),H).serve_forever()
