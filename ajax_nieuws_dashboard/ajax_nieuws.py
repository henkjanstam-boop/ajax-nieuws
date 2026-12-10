from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, urljoin
from urllib.request import Request, urlopen
from concurrent.futures import ThreadPoolExecutor, as_completed
import json, re, html as htmlmod, os, time, hashlib, threading
from html.parser import HTMLParser
from datetime import date, datetime, timezone, timedelta

VERSION = "v3.17"
BASE = os.path.dirname(os.path.abspath(__file__))
HEADLINER = "https://ajax.headliner.nl/"
ARTICLES_FILE = os.path.join(BASE, "articles_cache.json")

_CACHE = {}
CACHE_TTL = 300
_ARTICLES_LOCK = threading.Lock()
_ARTICLES_STORE = []
_LAST_AI_ERROR = ""
_AI_RUNNING = False


def _load_articles_disk():
    global _ARTICLES_STORE
    try:
        if os.path.exists(ARTICLES_FILE):
            with open(ARTICLES_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    _ARTICLES_STORE = data
    except Exception:
        pass


def _save_articles_disk():
    try:
        with open(ARTICLES_FILE, "w", encoding="utf-8") as f:
            json.dump(_ARTICLES_STORE[:40], f, ensure_ascii=False, indent=2)
    except Exception:
        pass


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
    unique_urls = list(dict.fromkeys(u for u in urls if u))
    if not unique_urls:
        return results
    with ThreadPoolExecutor(max_workers=min(6, len(unique_urls))) as ex:
        fut_map = {ex.submit(fetch_html, u, timeout): u for u in unique_urls}
        for fut in as_completed(fut_map):
            u = fut_map[fut]
            try:
                results[u] = fut.result()
            except Exception:
                results[u] = ""
    return results


def _now_nl():
    dt_utc = datetime.now(timezone.utc)
    y = dt_utc.year
    dst_start = datetime(y, 3, 31 - ((datetime(y, 3, 31).weekday() + 1) % 7), 1, 0, tzinfo=timezone.utc)
    dst_end = datetime(y, 10, 31 - ((datetime(y, 10, 31).weekday() + 1) % 7), 1, 0, tzinfo=timezone.utc)
    offset = timedelta(hours=2) if dst_start <= dt_utc < dst_end else timedelta(hours=1)
    return (dt_utc + offset).replace(tzinfo=None)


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


# ═══════════════════════════════════════════════════════
# AI NIEUWSREDACTIE (SNELLE 1-CALL FLASH-LITE BATCH)
# ═══════════════════════════════════════════════════════
_STOPWORDS = {
    "ajax", "amsterdam", "voor", "naar", "over", "met", "van", "het", "een",
    "zijn", "wordt", "heeft", "niet", "maar", "door", "weer", "ook", "nog",
    "bij", "uit", "aan", "dat", "die", "deze", "gaat", "gaan", "wil", "willen",
    "zegt", "aldus", "tegen", "onder", "tussen", "zonder", "eredivisie"
}


def _title_tokens(title):
    words = re.findall(r"[a-z0-9ëïöüéèáàóòúù]{4,}", (title or "").lower())
    return {w for w in words if w not in _STOPWORDS}


def _cluster_news_items(items, max_clusters=8):
    clusters = []
    for item in items[:60]:
        toks = _title_tokens(item["title"])
        if not toks:
            continue
        placed = False
        for cl in clusters:
            overlap = len(toks & cl["tokens"])
            min_len = max(1, min(len(toks), len(cl["tokens"])))
            if overlap >= 2 and (overlap / min_len) >= 0.4:
                cl["items"].append(item)
                cl["tokens"] |= toks
                placed = True
                break
        if not placed and len(clusters) < max_clusters:
            clusters.append({
                "tokens": set(toks),
                "items": [item]
            })
    return clusters


def _extract_og_image_from_html(page, base_url):
    patterns = [
        r'<meta[^>]+property=["\']og:image(?::secure_url)?["\'][^>]+content=["\']([^"\']+)',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image(?::secure_url)?["\']',
        r'<meta[^>]+name=["\']twitter:image(?::src)?["\'][^>]+content=["\']([^"\']+)',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']twitter:image(?::src)?["\']',
        r'"image"\s*:\s*\{\s*"@type"\s*:\s*"ImageObject"\s*,\s*"url"\s*:\s*"([^"]+)"',
        r'"image"\s*:\s*\[\s*"([^"]+)"',
        r'"image"\s*:\s*"(https?://[^"]+\.(?:jpg|jpeg|webp|png)[^"]*)"'
    ]
    for pat in patterns:
        m = re.search(pat, page, re.I)
        if m:
            cand = urljoin(base_url, htmlmod.unescape(m.group(1)).replace("\\/", "/"))
            if not any(x in cand.lower() for x in ("logo", "favicon", "headliner", "placeholder")):
                return cand
    return ""


def _extract_article_body(url):
    try:
        headliner_page = fetch_html(url, timeout=6)
        img = _extract_og_image_from_html(headliner_page, url)
        page = headliner_page
        unescaped_hl = htmlmod.unescape(headliner_page).replace("\\/", "/")

        # 1. Zoek rechtstreeks naar externe artikel-URL's (ook zonder www. of //)
        m_ext = re.search(
            r'((?:https?:)?//(?:[a-z0-9-]+\.)?(?:voetbalprimeur\.nl|ajaxshowtime\.com|soccernews\.nl|fcupdate\.nl|vi\.nl|espn\.nl|voetbalnieuws\.nl|footballtransfers\.com|nu\.nl|nos\.nl|ad\.nl|telegraaf\.nl|lc\.nl|parool\.nl|gelderlander\.nl)/[^"\'<>\s&]+)',
            unescaped_hl, re.I
        )

        # 2. Zoek anders een meta-refresh, JS-redirect of relatieve Headliner-doorverwijslink
        if not m_ext:
            m_meta = re.search(r'(?:url=|location\.href\s*=\s*)(["\']?)((?:https?:)?//[^"\'\s>;]+|/[^"\'\s>;]+)\1', unescaped_hl, re.I)
            if m_meta and "headliner.nl/headliner.php?c=" not in m_meta.group(2).lower():
                m_ext = m_meta
        if not m_ext:
            m_rel = re.search(r'href=["\']([^"\']*(?:go=|out|redirect|klik|link|ext)[^"\']+)["\']', unescaped_hl, re.I)
            if m_rel:
                m_ext = m_rel

        if m_ext:
            raw_ext = m_ext.group(m_ext.lastindex)
            if raw_ext.startswith("//"):
                raw_ext = "https:" + raw_ext
            ext_url = urljoin(url, raw_ext)
            ext_page = fetch_html(ext_url, timeout=6)
            if ext_page:
                page = ext_page
                url = ext_url
                ext_img = _extract_og_image_from_html(ext_page, ext_url)
                if ext_img:
                    img = ext_img

        # 3. Fallback: zoek een artikelafbeelding (<img src="...">) als og:image en JSON-LD ontbreken
        if not img:
            for m_img in re.finditer(r'<img[^>]+(?:src|data-src)=["\']((?:https?:)?//[^"\']+\.(?:jpg|jpeg|webp|png)[^"\']*)["\']', page, re.I):
                cand = htmlmod.unescape(m_img.group(1))
                if cand.startswith("//"):
                    cand = "https:" + cand
                low = cand.lower()
                if not any(x in low for x in ("logo", "favicon", "headliner", "placeholder", "avatar", "icon", "sprite", "1x1", "banner")):
                    img = cand
                    break

        paras = re.findall(r'<p\b[^>]*>(.*?)</p>', page, re.I | re.S)
        cleaned = [clean(p) for p in paras if len(clean(p)) > 55]
        text = "\n".join(cleaned[:10])
        return text[:3200], url, img
    except Exception:
        return "", url, ""

def _call_gemini_editorial_batch(clusters):
    global _LAST_AI_ERROR
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        _LAST_AI_ERROR = "GEMINI_API_KEY ontbreekt"
        return []

    all_urls = [it["url"] for cl in clusters for it in cl["items"][:3]]
    extracted_map = {}
    if all_urls:
        with ThreadPoolExecutor(max_workers=6) as ex:
            futs = {ex.submit(_extract_article_body, u): u for u in dict.fromkeys(all_urls)}
            for fut in as_completed(futs):
                u = futs[fut]
                try:
                    extracted_map[u] = fut.result()
                except Exception:
                    extracted_map[u] = ("", u, "")

    cluster_blocks = []
    meta_by_idx = {}
    for c_idx, cl in enumerate(clusters, 1):
        source_blocks = []
        sources_meta = []
        best_image = ""
        for s_idx, it in enumerate(cl["items"][:3], 1):
            body, resolved_url, img = extracted_map.get(it["url"], ("", it["url"], ""))
            if img and not best_image:
                best_image = img
            sources_meta.append({
                "name": it["source"],
                "title": it["title"],
                "url": resolved_url,
                "time": it["time"]
            })
            snippet = body[:750] if body else "(Alleen kop beschikbaar.)"
            source_blocks.append(f"  Bron {s_idx} ({it['source']} - {it['time']}): {it['title']}\n  {snippet}")

        meta_by_idx[c_idx] = {
            "image": best_image,
            "default_cat": cl["items"][0].get("category", "nieuws"),
            "time": cl["items"][0]["time"],
            "sources": sources_meta,
            "cid": cl["cid"]
        }
        cluster_blocks.append(f"=== ONDERWERP {c_idx} ===\n" + "\n".join(source_blocks))

    prompt = (
        "Je bent eindredacteur van een Nederlandse Ajax-nieuwsapp. "
        "Schrijf voor ELK genummerd onderwerp hieronder één feitelijk, vlot Nederlands nieuwsartikel in eigen woorden.\n"
        "Geef UITSLUITEND geldig JSON terug in deze vorm:\n"
        '{"articles": [{"topic": 1, "headline": "Kop (max 95 tekens)", '
        '"summary": "Korte samenvatting in 1-2 zinnen.", '
        '"body": "Volledig bericht in 2 alinea\'s gescheiden door \\n\\n.", '
        '"category": "nieuws|transfer|wedstrijd|jong|jeugd|vrouwen"}]}\n\n'
        + "\n\n".join(cluster_blocks)
    )

    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.35,
            "maxOutputTokens": 4096,
            "responseMimeType": "application/json",
            "thinkingConfig": {"thinkingBudget": 0}
        }
    }

    models = ["gemini-3.5-flash-lite", "gemini-3.6-flash", "gemini-3.8-flash", "gemini-3.1-flash-lite"]
    for model in models:
        endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        req = Request(
            endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
            method="POST"
        )
        try:
            with urlopen(req, timeout=75) as resp:
                raw = json.loads(resp.read().decode("utf-8"))
            txt = raw["candidates"][0]["content"]["parts"][0]["text"]
            parsed = json.loads(txt)
            out = []
            for item in parsed.get("articles") or []:
                t_idx = int(item.get("topic") or 0)
                meta = meta_by_idx.get(t_idx)
                if not meta or not item.get("headline") or not item.get("body"):
                    continue
                out.append({
                    "id": meta["cid"],
                    "headline": clean(item["headline"]),
                    "summary": clean(item.get("summary", "")),
                    "body": item["body"].strip(),
                    "image": meta["image"],
                    "category": item.get("category") or meta["default_cat"],
                    "time": meta["time"],
                    "created_at": _now_nl().strftime("%H:%M"),
                    "sources": meta["sources"],
                    "source_count": len(meta["sources"])
                })
            if out:
                _LAST_AI_ERROR = ""
                return out
        except Exception as e:
            detail = ""
            if hasattr(e, "read"):
                try:
                    detail = e.read().decode("utf-8", "ignore")
                except Exception:
                    pass
            _LAST_AI_ERROR = f"[{model}] {e} {detail}".strip()[:450]
            continue
    return []


def refresh_ai_articles():
    global _AI_RUNNING, _LAST_AI_ERROR
    if _AI_RUNNING or not os.environ.get("GEMINI_API_KEY"):
        return
    _AI_RUNNING = True
    try:
        items = _cached("news_items", fetch_news, ttl=120)
        if not items:
            _LAST_AI_ERROR = "Geen bronberichten opgehaald van Headliner"
            return
        clusters = _cluster_news_items(items, max_clusters=8)
        with _ARTICLES_LOCK:
            existing_ids = {a["id"]: a for a in _ARTICLES_STORE}

        new_clusters = []
        for cl in clusters:
            sig_base = "|".join(sorted(x["title"].lower()[:60] for x in cl["items"]))
            cid = hashlib.sha1(sig_base.encode("utf-8")).hexdigest()[:12]
            if cid not in existing_ids:
                cl["cid"] = cid
                new_clusters.append(cl)
            elif not existing_ids[cid].get("image"):
                for it in cl["items"][:3]:
                    _, _, found_img = _extract_article_body(it["url"])
                    if found_img:
                        existing_ids[cid]["image"] = found_img
                        with _ARTICLES_LOCK:
                            _save_articles_disk()
                        break

        if new_clusters:
            new_articles = _call_gemini_editorial_batch(new_clusters)
            if new_articles:
                with _ARTICLES_LOCK:
                    for art in reversed(new_articles):
                        _ARTICLES_STORE.insert(0, art)
                    del _ARTICLES_STORE[35:]
                    _save_articles_disk()
    except Exception as e:
        _LAST_AI_ERROR = str(e)[:400]
    finally:
        _AI_RUNNING = False


def _ai_background_loop():
    time.sleep(2)
    while True:
        refresh_ai_articles()
        time.sleep(30 * 60)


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
        return _extract_og_image_from_html(page, url)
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
    low = n.lower().strip(".")
    mapping = {
        "ajax amsterdam": "Ajax",
        "afc ajax": "Ajax",
        "ajax": "Ajax",
        "psv eindhoven": "PSV",
        "psv": "PSV",
        "feyenoord rotterdam": "Feyenoord",
        "feyenoord": "Feyenoord",
        "az alkmaar": "AZ",
        "az": "AZ",
        "nec nijmegen": "N.E.C. Nijmegen",
        "n.e.c. nijmegen": "N.E.C. Nijmegen",
        "n.e.c": "N.E.C. Nijmegen",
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
        "willem ii": "Willem II",
        "pec zwolle": "PEC Zwolle",
        "go ahead eagles": "Go Ahead Eagles",
        "go ahead": "Go Ahead Eagles",
        "fortuna sittard": "Fortuna Sittard",
        "fortuna": "Fortuna Sittard",
        "fc utrecht": "FC Utrecht",
        "utrecht": "FC Utrecht",
        "fc twente": "FC Twente",
        "twente": "FC Twente",
        "fc groningen": "FC Groningen",
        "groningen": "FC Groningen",
        "ado den haag": "ADO Den Haag",
        "ado": "ADO Den Haag",
        "sc cambuur": "SC Cambuur",
        "cambuur": "SC Cambuur",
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


def _detect_tt_live_marker(line):
    m_min = re.search(r'\b(\d{1,3}(?:\+\d{1,2})?)\s*[\'’]', line)
    if m_min:
        return f"{m_min.group(1)}'"
    if re.search(r'\brust\b', line, re.I):
        return "Rust"
    m_half = re.search(r'\b([12]e\s*h(?:elft)?|verl\.?|strafsch\.?)\b', line, re.I)
    if m_half:
        return m_half.group(1).strip()
    return ""


def _parse_nos_teletekst(raw_jsons):
    lookup = {}
    tt_aliases = [
        ("go ahead eagles", "Go Ahead Eagles"),
        ("sparta rotterdam", "Sparta Rotterdam"),
        ("fortuna sittard", "Fortuna Sittard"),
        ("sc heerenveen", "sc Heerenveen"),
        ("fc groningen", "FC Groningen"),
        ("ado den haag", "ADO Den Haag"),
        ("fc utrecht", "FC Utrecht"),
        ("sc cambuur", "SC Cambuur"),
        ("pec zwolle", "PEC Zwolle"),
        ("fc twente", "FC Twente"),
        ("heerenveen", "sc Heerenveen"),
        ("excelsior", "Excelsior Rotterdam"),
        ("feyenoord", "Feyenoord"),
        ("willem ii", "Willem II"),
        ("go ahead", "Go Ahead Eagles"),
        ("groningen", "FC Groningen"),
        ("cambuur", "SC Cambuur"),
        ("fortuna", "Fortuna Sittard"),
        ("utrecht", "FC Utrecht"),
        ("telstar", "Telstar"),
        ("sparta", "Sparta Rotterdam"),
        ("twente", "FC Twente"),
        ("ajax", "Ajax"),
        ("psv", "PSV"),
        ("nec", "N.E.C. Nijmegen"),
        ("ado", "ADO Den Haag"),
        ("az", "AZ"),
    ]
    month_alt = "|".join(MONTHS.keys())
    today_yr = date.today().year

    for raw in raw_jsons:
        if not raw:
            continue
        try:
            obj = json.loads(raw)
            content = obj.get("content") or ""
            stripped = re.sub(r'<[^>]+>', ' ', htmlmod.unescape(content))
            lines = [re.sub(r'\s+', ' ', ln).strip() for ln in stripped.splitlines() if ln.strip()]
            cur_date = ""
            for ln in lines:
                dm = re.search(rf'\b(\d{{1,2}})\s+({month_alt})\b', ln, re.I)
                if dm:
                    ds, ms = dm.groups()
                    try:
                        cur_date = date(today_yr, MONTHS[ms.lower()], int(ds)).isoformat()
                    except ValueError:
                        pass

                found = []
                for alias, norm in tt_aliases:
                    for m_a in re.finditer(rf'(?<![a-z]){re.escape(alias)}(?![a-z])', ln, re.I):
                        found.append((m_a.start(), norm))
                found.sort(key=lambda x: x[0])

                ordered = []
                for _, cname in found:
                    if cname not in ordered:
                        ordered.append(cname)

                if len(ordered) >= 2:
                    h, a = ordered[0], ordered[1]
                    info = lookup.setdefault((h.lower(), a.lower()), {})
                    if cur_date:
                        info["date"] = cur_date
                    tm = _extract_kickoff_time(ln)
                    if tm:
                        info["time"] = tm
                    sc = re.search(r'(?<!\d)(\d{1,2})\s*-\s*(\d{1,2})(?!\d)', ln)
                    if sc:
                        x1, x2 = int(sc.group(1)), int(sc.group(2))
                        if x1 <= 12 and x2 <= 12:
                            info["score"] = f"{x1} - {x2}"
                            live_marker = _detect_tt_live_marker(ln)
                            is_explicit_end = bool(re.search(r'\b(?:eind|eindstand|afl\.?)\b', ln, re.I))
                            if live_marker and not is_explicit_end:
                                info["is_live"] = True
                                info["live_label"] = live_marker
                            elif is_explicit_end:
                                info["is_live"] = False
        except Exception:
            continue
    return lookup


def _is_within_live_window(match_date, kickoff_time, now_nl):
    if not match_date or not kickoff_time:
        return False
    try:
        ko_dt = datetime.fromisoformat(f"{match_date}T{kickoff_time}:00")
        elapsed = (now_nl - ko_dt).total_seconds() / 60.0
        return -5 <= elapsed <= 135
    except Exception:
        return False


def _build_eredivisie_program():
    today = date.today()
    now_nl = _now_nl()
    saison_id = today.year if today.month >= 7 else today.year - 1

    tm_main_url = "https://www.transfermarkt.nl/eredivisie/spieltag/wettbewerb/NL1"
    tm_full_url = f"https://www.transfermarkt.nl/eredivisie/gesamtspielplan/wettbewerb/NL1/saison_id/{saison_id}"
    tt818_url = "https://teletekst-data.nos.nl/json/818"
    tt819_url = "https://teletekst-data.nos.nl/json/819"

    pages = _fetch_many([tm_main_url, tm_full_url, tt818_url, tt819_url, AJAX_MATCHES], timeout=6)

    tt_lookup = _parse_nos_teletekst([pages.get(tt818_url, ""), pages.get(tt819_url, "")])
    full_lookup = {
        (m["home"].lower(), m["away"].lower()): m
        for m in _parse_tm_html(pages.get(tm_full_url, ""))
    }

    all_matches = []
    seen = set()

    tm_page = pages.get(tm_main_url, "")
    for m in _parse_tm_html(tm_page):
        k = (m["home"].lower(), m["away"].lower())
        if k not in seen:
            seen.add(k)
            all_matches.append(m)

    cur_round = None
    sel_block = re.search(r'<select[^>]+name=["\']spieltag["\'][^>]*>(.*?)</select>', tm_page, re.I | re.S)
    if sel_block:
        opt = re.search(r'<option[^>]+value=["\'](\d{1,2})["\'][^>]*selected', sel_block.group(1), re.I)
        if not opt:
            opt = re.search(r'<option[^>]+selected[^>]*value=["\'](\d{1,2})["\']', sel_block.group(1), re.I)
        if opt:
            cur_round = int(opt.group(1))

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

    for m in all_matches:
        key = (m["home"].lower(), m["away"].lower())
        for src_lookup in (full_lookup, tt_lookup):
            hit = src_lookup.get(key)
            if not hit:
                continue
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

                is_live = hit.get("is_live")
                if is_live is None:
                    is_live = _is_within_live_window(m.get("date"), m.get("time"), now_nl)

                if is_live:
                    m["state"] = "live"
                    m["status"] = "LIVE"
                    m["status_label"] = hit.get("live_label") or "LIVE"
                else:
                    m["state"] = "finished"
                    m["status"] = "Eindstand"
                    m["status_label"] = "Eindstand"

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
    return _cached("eredivisie_program", _build_eredivisie_program, ttl=30)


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

    return _cached("ajax_squad", _build, ttl=300)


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


def _tm_player_photo(cell):
    for img in cell.get("imgs", []):
        src = (img.get("data-src") or img.get("src") or "").strip()
        if src and ("portrait" in src.lower() or "/spieler" in src.lower()):
            return src
    return ""


TRANSFERMARKT_INJURIES = "https://www.transfermarkt.nl/ajax-amsterdam/sperrenundverletzungen/verein/610"
TRANSFERMARKT_RUMOURS = "https://www.transfermarkt.nl/ajax-amsterdam/geruechte/verein/610"


def fetch_ajax_injuries():
    def _build():
        out = []
        seen = set()
        try:
            page = fetch_html(TRANSFERMARKT_INJURIES, 8)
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

    return _cached("ajax_injuries", _build, ttl=300)


def fetch_ajax_rumours():
    def _build():
        incoming = []
        outgoing = []
        seen = set()
        roster_names = {_norm_name(n) for _, n, _ in AJAX_ROSTER_2627}

        try:
            page = fetch_html(TRANSFERMARKT_RUMOURS, 8)
            parser = _TMTableParser()
            parser.feed(page)
            for row in parser.rows:
                cells = row["cells"]
                if len(cells) < 3:
                    continue
                name = ""
                photo = ""
                for c in cells[:3]:
                    cand = _tm_player_name(c).strip()
                    if cand:
                        name = cand
                        photo = _tm_player_photo(c)
                        break
                if not name or name.lower() in seen:
                    continue

                club = ""
                for c in cells[1:]:
                    for img in c.get("imgs", []):
                        src = (img.get("src") or img.get("data-src") or "").lower()
                        if "wappen" in src:
                            alt = (img.get("alt") or img.get("title") or "").strip()
                            if alt and "ajax" not in alt.lower():
                                club = alt
                                break
                    if not club:
                        for a in c.get("links", []):
                            href = a.get("href", "")
                            if "/verein/" in href and "/610" not in href:
                                title = (a.get("title") or "").strip()
                                if title and "ajax" not in title.lower():
                                    club = title
                                    break
                    if club:
                        break

                texts = [_tm_cell_text(c).strip() for c in cells[1:]]
                prob = "—"
                market = "—"
                rumour_date = ""
                for t in texts:
                    if "%" in t and prob == "—":
                        prob = t
                    elif ("€" in t or "mln" in t.lower() or "k" in t.lower() and re.search(r'\d', t)) and market == "—":
                        market = t
                    elif re.search(r'\d{1,2}[./-]\d{1,2}[./-]\d{2,4}', t) and not rumour_date:
                        rumour_date = t
                    elif not club and t and name.lower() not in t.lower() and "ajax" not in t.lower() and len(t) > 2:
                        club = t

                is_out = _norm_name(name) in roster_names
                direction = "out" if is_out else "in"
                seen.add(name.lower())

                entry = {
                    "direction": direction,
                    "name": name,
                    "player": name,
                    "club": club or "Onbekende club",
                    "market": market,
                    "rating": prob,
                    "probability": prob,
                    "date": rumour_date,
                    "photo": photo
                }
                if is_out:
                    outgoing.append(entry)
                else:
                    incoming.append(entry)
        except Exception:
            pass

        return {"incoming": incoming, "outgoing": outgoing}

    return _cached("ajax_rumours", _build, ttl=300)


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
            if p == "/manifest.json":
                return self.send_file(os.path.join(BASE, "manifest.json"), "application/manifest+json; charset=utf-8")
            if p == "/service-worker.js":
                return self.send_file(os.path.join(BASE, "service-worker.js"), "application/javascript; charset=utf-8")
            if p == "/api/version":
                return self.send_json({"version": VERSION})
            if p == "/api/articles":
                with _ARTICLES_LOCK:
                    arts = list(_ARTICLES_STORE)
                return self.send_json({
                    "version": VERSION,
                    "ai_enabled": bool(os.environ.get("GEMINI_API_KEY")),
                    "running": _AI_RUNNING,
                    "last_error": _LAST_AI_ERROR,
                    "articles": arts
                })
            if p == "/api/squad":
                players = fetch_squad()
                team_games = max((x.get("games", 0) for x in players), default=0)
                return self.send_json({"version": VERSION, "players": players, "team_games": team_games})
            if p == "/api/injuries":
                return self.send_json({"version": VERSION, "injuries": fetch_ajax_injuries()})
            if p == "/api/rumours":
                rumours = fetch_ajax_rumours()
                return self.send_json({
                    "version": VERSION,
                    "incoming": rumours["incoming"],
                    "outgoing": rumours["outgoing"],
                    "rumours": rumours["incoming"] + rumours["outgoing"]
                })
            if p in ("/api/stand", "/api/standings"):
                stand = fetch_stand()
                return self.send_json({"version": VERSION, "stand": stand, "standings": stand})
            if p == "/api/eredivisie-program":
                prog = fetch_eredivisie_program()
                today_iso = date.today().isoformat()
                filtered = [m for m in prog if m.get("score") or m["date"] >= today_iso]
                results = [m for m in filtered if m.get("state") == "finished"]
                upcoming = [m for m in filtered if m.get("state") != "finished"]
                return self.send_json({
                    "version": VERSION,
                    "matches": filtered,
                    "program": upcoming,
                    "upcoming": upcoming,
                    "results": results,
                    "uitslagen": results
                })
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
                items = _cached("news_items", fetch_news, ttl=120)
                if not items:
                    return self.send_json({"version": VERSION, "items": [], "error": "Geen getimede berichten gevonden."}, 502)
                featured = _cached("featured_news", lambda: featured_voetbalprimeur(items), ttl=120)
                return self.send_json({"version": VERSION, "items": items, "featured": featured})
            if p == "/api/refresh":
                _CACHE.clear()
                threading.Thread(target=refresh_ai_articles, daemon=True).start()
                return self.send_json({"version": VERSION, "ok": True})
            if p == "/api/reset-articles":
                with _ARTICLES_LOCK:
                    _ARTICLES_STORE.clear()
                    _save_articles_disk()
                _CACHE.clear()
                threading.Thread(target=refresh_ai_articles, daemon=True).start()
                return self.send_json({"version": VERSION, "reset": True})
            self.send_response(404)
            self.end_headers()
        except Exception as e:
            self.send_json({"version": VERSION, "error": str(e)}, 500)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    _load_articles_disk()
    threading.Thread(target=_ai_background_loop, daemon=True).start()
    port = int(os.environ.get("PORT", "8765"))
    host = "0.0.0.0"
    print(f"Ajax Nieuws {VERSION} draait op poort {port}")
    ThreadingHTTPServer((host, port), H).serve_forever()
