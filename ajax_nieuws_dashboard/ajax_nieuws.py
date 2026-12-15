import os
import re
import json
import time
import hashlib
import html as htmlmod
import threading
import urllib.request
import urllib.parse
from urllib.parse import urljoin
from datetime import datetime, timezone, timedelta
from concurrent.futures import ThreadPoolExecutor
from flask import Flask, jsonify, send_from_directory

app = Flask(__name__, static_folder=".", static_url_path="")

VERSION = "v3.20"
BOOT_TIME = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "nl-NL,nl;q=0.9,en-US;q=0.8,en;q=0.7",
}

_CACHE = {}
_CACHE_LOCK = threading.Lock()
_ARTICLE_STORE = {}
_ARTICLE_ORDER = []
_ARTICLE_LOCK = threading.Lock()
_AI_WORKER_LOCK = threading.Lock()
_AI_LAST_ERROR = ""
_AI_LAST_RUN = ""
_AI_RAW_DEBUG = ""

ARTICLE_TTL = 48 * 3600
MAX_STORED_ARTICLES = 60

AJAX_KEYWORDS = (
    "ajax", "ajacied", "ajacieden", "farioli", "grim", "heitinga",
    "johancruijffarena", "johan cruijff arena", "de toekomst",
    "jong ajax", "ajax vrouwen", "kroes", "beuker", "geelen",
    "berghuis", "brobbey", "taylor", "henderson", "pasveer",
    "sutalo", "hato", "rengsch", "godts", "traore", "weghorst",
    "klaassen", "fitz-jim", "baas", "gorter", "ramaj", "mokio",
    "bounida", "edvardsen", "rosa", "regeer", "matheus", "gloukh",
    "moro", "dolberg", "itakura", "mc-connell", "jaros", "heesakkers",
    "stehur", "bouman"
)

STOPWORDS = {
    "de", "het", "een", "en", "van", "in", "op", "te", "met", "voor", "dat",
    "die", "is", "was", "zijn", "naar", "bij", "uit", "over", "als", "aan",
    "door", "om", "tot", "ook", "nog", "wel", "niet", "geen", "maar", "want",
    "of", "na", "onder", "tegen", "tussen", "hun", "zij", "hij", "ik", "wij",
    "je", "u", "er", "hier", "daar", "wie", "wat", "waar", "hoe", "zo",
    "ajax", "amsterdam", "amsterdammers", "ajacieden", "ajacied", "club",
    "wedstrijd", "duel", "seizoen", "eredivisie", "nieuws", "update"
}


def cached(key, ttl, fn):
    now = time.time()
    with _CACHE_LOCK:
        if key in _CACHE:
            ts, val = _CACHE[key]
            if now - ts < ttl:
                return val
    val = fn()
    with _CACHE_LOCK:
        _CACHE[key] = (now, val)
    return val


def fetch_html(url, timeout=10, extra_headers=None):
    hdrs = dict(HEADERS)
    if extra_headers:
        hdrs.update(extra_headers)
    req = urllib.request.Request(url, headers=hdrs)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        charset = resp.headers.get_content_charset() or "utf-8"
        try:
            return raw.decode(charset, errors="replace")
        except Exception:
            return raw.decode("utf-8", errors="replace")


def _fetch_json(url, timeout=10):
    raw = fetch_html(url, timeout=timeout, extra_headers={"Accept": "application/json,text/plain,*/*"})
    return json.loads(raw)


def _espn_stat(stats_list, *names):
    for s in stats_list or []:
        if s.get("name") in names or s.get("shortDisplayName") in names:
            val = s.get("displayValue")
            if val is not None:
                return str(val)
    return "0"


def clean(text):
    if not text:
        return ""
    text = re.sub(r"<[^>]+>", " ", text)
    text = htmlmod.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def is_ajax_related(title, summary=""):
    blob = f"{title} {summary}".lower()
    return any(k in blob for k in AJAX_KEYWORDS)


def _normalize_title_words(title):
    words = re.findall(r"[a-zà-ÿ0-9]{3,}", (title or "").lower())
    return {w for w in words if w not in STOPWORDS}


def _extract_og_image_from_html(page_html, base_url=""):
    if not page_html:
        return ""
    patterns = [
        r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image["\']',
        r'<meta[^>]+name=["\']twitter:image(?::src)?["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']twitter:image(?::src)?["\']',
    ]
    for pat in patterns:
        m = re.search(pat, page_html, re.I)
        if m:
            img = htmlmod.unescape(m.group(1)).strip()
            if img.startswith("//"):
                img = "https:" + img
            elif img.startswith("/") and base_url:
                img = urljoin(base_url, img)
            low = img.lower()
            if img.startswith("http") and not any(x in low for x in ("logo", "favicon", "headliner", "placeholder", "default", "avatar", "1x1")):
                return img
    return ""


def _parse_rss_items(xml_text, default_source):
    items = []
    for block in re.findall(r"<item\b[^>]*>(.*?)</item>", xml_text, re.S | re.I):
        m_title = re.search(r"<title\b[^>]*>(.*?)</title>", block, re.S | re.I)
        m_link = re.search(r"<link\b[^>]*>(.*?)</link>", block, re.S | re.I)
        m_desc = re.search(r"<description\b[^>]*>(.*?)</description>", block, re.S | re.I)
        m_content = re.search(r"<content:encoded\b[^>]*>(.*?)</content:encoded>", block, re.S | re.I)
        m_date = re.search(r"<pubDate\b[^>]*>(.*?)</pubDate>", block, re.S | re.I)
        m_src = re.search(r"<source\b[^>]*>(.*?)</source>", block, re.S | re.I)

        raw_title = clean(re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", m_title.group(1), flags=re.S)) if m_title else ""
        link = clean(re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", m_link.group(1), flags=re.S)) if m_link else ""
        desc = clean(re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", m_desc.group(1), flags=re.S)) if m_desc else ""
        full_content = clean(re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", m_content.group(1), flags=re.S)) if m_content else ""
        pub = clean(m_date.group(1)) if m_date else ""
        src = clean(re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", m_src.group(1), flags=re.S)) if m_src else default_source

        if " - " in raw_title and default_source == "Google Nieuws":
            parts = raw_title.rsplit(" - ", 1)
            raw_title = parts[0].strip()
            if len(parts[1].strip()) < 35:
                src = parts[1].strip()

        img = ""
        m_media = re.search(r'<(?:media:content|media:thumbnail|enclosure)\b[^>]+url=["\']([^"\']+)["\']', block, re.I)
        if m_media:
            img = htmlmod.unescape(m_media.group(1)).strip()
        if not img and m_desc:
            m_img = re.search(r'<img[^>]+src=["\']([^"\']+)["\']', m_desc.group(1), re.I)
            if m_img:
                img = htmlmod.unescape(m_img.group(1)).strip()
        if not img and m_content:
            m_img2 = re.search(r'<img[^>]+src=["\']([^"\']+)["\']', m_content.group(1), re.I)
            if m_img2:
                img = htmlmod.unescape(m_img2.group(1)).strip()

        time_str = ""
        m_tm = re.search(r"\b(\d{2}:\d{2}):\d{2}\b", pub)
        if m_tm:
            time_str = m_tm.group(1)

        rich_summary = full_content if len(full_content) > len(desc) else desc
        if raw_title and link and is_ajax_related(raw_title, rich_summary):
            items.append({
                "title": raw_title,
                "url": link,
                "source": src or default_source,
                "time": time_str or "Vandaag",
                "summary": rich_summary[:3000],
                "image": img,
                "category": "nieuws",
            })
    return items


# ---------------------------------------------------------
# 1. NIEUWS UIT MEERDERE BRONNEN (Directe RSS + Headliner)
# ---------------------------------------------------------
def _scrape_headliner():
    url = "https://ajax.headliner.nl/"
    page = fetch_html(url, timeout=10)
    items = []
    seen = set()

    for m in re.finditer(r'<a\b([^>]*)>(.*?)</a>', page, re.S | re.I):
        attrs, inner = m.group(1), m.group(2)
        href_m = re.search(r'href=["\']([^"\']+)["\']', attrs, re.I)
        if not href_m:
            continue
        href = htmlmod.unescape(href_m.group(1)).strip()
        if "headliner.php?c=" not in href:
            continue

        full_url = urljoin(url, href)
        if full_url in seen:
            continue

        title = clean(inner)
        if len(title) < 18 or "lees verder" in title.lower():
            continue

        seen.add(full_url)
        tail = page[m.end():m.end() + 700]
        tail_txt = clean(tail)

        source = "Ajax Nieuws"
        m_src = re.search(
            r"\b(Ajax Showtime|VoetbalPrimeur|Voetbal International|VI\.nl|NOS|NU\.nl|AD|De Telegraaf|"
            r"ESPN|SoccerNews|FCUpdate|FootballTransfers|Ajax\.nl|AT5|NH Nieuws|Parool|Het Parool|"
            r"Voetbalzone|Goal|Ziggo Sport|RTL Nieuws|Leeuwarder Courant|De Gelderlander|Trouw|Volkskrant)\b",
            tail_txt, re.I
        )
        if m_src:
            source = m_src.group(1)

        t_m = re.search(r"\b(\d{1,2}:\d{2})\b", tail_txt)
        time_str = t_m.group(1) if t_m else "Vandaag"

        items.append({
            "title": title,
            "url": full_url,
            "source": source,
            "time": time_str,
            "summary": "",
            "image": "",
            "category": "nieuws",
        })
    return items


def _scrape_rss_sources():
    feeds = [
        ("https://www.ajaxshowtime.com/rss", "Ajax Showtime"),
        ("https://www.voetbalprimeur.nl/rss/nieuws.xml", "VoetbalPrimeur"),
        ("https://www.fcupdate.nl/rss", "FCUpdate"),
        ("https://www.soccernews.nl/feed/", "SoccerNews"),
        ("https://nu.nl/rss/Sport", "NU.nl"),
        ("https://feeds.nos.nl/nossportvoetbal", "NOS Voetbal"),
        ("https://news.google.com/rss/search?q=AFC+Ajax+OR+%22Ajax%22+voetbal+when:2d&hl=nl&gl=NL&ceid=NL:nl", "Google Nieuws"),
    ]
    all_rss = []

    def load_one(feed_tuple):
        f_url, f_src = feed_tuple
        try:
            xml = fetch_html(f_url, timeout=7)
            return _parse_rss_items(xml, f_src)
        except Exception:
            return []

    with ThreadPoolExecutor(max_workers=6) as ex:
        for res in ex.map(load_one, feeds):
            all_rss.extend(res)
    return all_rss


def scrape_all_news():
    hl_items = []
    rss_items = []
    try:
        rss_items = _scrape_rss_sources()
    except Exception:
        pass
    try:
        hl_items = _scrape_headliner()
    except Exception:
        pass

    merged = []
    seen_titles = set()
    # Directe RSS-feeds eerst (bevatten de directe URL + volledige <content:encoded> tekst)
    for item in rss_items + hl_items:
        norm_t = re.sub(r"[^a-z0-9]", "", item["title"].lower())[:55]
        if not norm_t or norm_t in seen_titles:
            continue
        seen_titles.add(norm_t)
        merged.append(item)

    featured = None
    if merged:
        featured = dict(merged[0])
        if not featured.get("image"):
            try:
                _, _, img = _extract_article_body(featured["url"])
                if img:
                    featured["image"] = img
                    merged[0]["image"] = img
            except Exception:
                pass

    return {"items": merged[:60], "featured": featured}


# ---------------------------------------------------------
# 2. GEMINI REDACTIE-ARTIKELEN (MET FULL-TEXT EXTRACTIE)
# ---------------------------------------------------------
def _cluster_news_items(items):
    clusters = []
    for item in items:
        words = _normalize_title_words(item["title"])
        if not words:
            continue
        best_cluster = None
        best_score = 0.0
        for cl in clusters:
            overlap = len(words & cl["words"])
            union = len(words | cl["words"]) or 1
            jaccard = overlap / union
            if overlap >= 2 and jaccard >= 0.22 and jaccard > best_score:
                best_score = jaccard
                best_cluster = cl
        if best_cluster:
            if not any(s["source"] == item["source"] and s["title"] == item["title"] for s in best_cluster["items"]):
                best_cluster["items"].append(item)
                best_cluster["words"] |= words
        else:
            clusters.append({
                "words": set(words),
                "items": [item],
            })

    clusters.sort(key=lambda c: (-len(c["items"]),))
    return clusters[:12]


def _extract_article_body(url):
    try:
        headliner_page = fetch_html(url, timeout=6)
        img = _extract_og_image_from_html(headliner_page, url)
        page = headliner_page
        unescaped_hl = htmlmod.unescape(headliner_page).replace("\\/", "/")

        m_ext = re.search(
            r'((?:https?:)?//(?:[a-z0-9-]+\.)?(?:voetbalprimeur\.nl|ajaxshowtime\.com|soccernews\.nl|fcupdate\.nl|vi\.nl|espn\.nl|voetbalnieuws\.nl|footballtransfers\.com|nu\.nl|nos\.nl|ad\.nl|telegraaf\.nl|lc\.nl|parool\.nl|gelderlander\.nl)/[^"\'<>\s&]+)',
            unescaped_hl, re.I
        )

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

        if not img:
            for m_img in re.finditer(r'<img[^>]+(?:src|data-src)=["\']((?:https?:)?//[^"\']+\.(?:jpg|jpeg|webp|png)[^"\']*)["\']', page, re.I):
                cand = htmlmod.unescape(m_img.group(1))
                if cand.startswith("//"):
                    cand = "https:" + cand
                low = cand.lower()
                if not any(x in low for x in ("logo", "favicon", "headliner", "placeholder", "avatar", "icon", "sprite", "1x1", "banner")):
                    img = cand
                    break

        chunks = []
        m_ld = re.search(r'"articleBody"\s*:\s*"([^"]{80,})"', page)
        if m_ld:
            chunks.append(clean(m_ld.group(1).replace("\\n", " ").replace('\\"', '"')))

        m_desc = re.search(r'<meta[^>]+(?:name|property)=["\'](?:og:)?description["\'][^>]+content=["\']([^"\']{40,})["\']', page, re.I)
        if m_desc:
            chunks.append(clean(m_desc.group(1)))

        paras = re.findall(r'<p\b[^>]*>(.*?)</p>', page, re.I | re.S)
        for p in paras:
            cp = clean(p)
            if len(cp) > 50 and not any(x in cp.lower() for x in ("cookie", "privacy", "abonneer", "inloggen", "lees ook")):
                chunks.append(cp)

        seen_c = set()
        unique_chunks = []
        for c in chunks:
            key = c[:40].lower()
            if key not in seen_c:
                seen_c.add(key)
                unique_chunks.append(c)

        text = "\n".join(unique_chunks[:12])
        return text[:3500], url, img
    except Exception:
        return "", url, ""


def _parse_json_from_gemini(raw_text):
    raw_text = (raw_text or "").strip()
    if not raw_text:
        return None
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_text, flags=re.I | re.S).strip()
    try:
        return json.loads(cleaned)
    except Exception:
        pass
    m_obj = re.search(r"\{.*\}", cleaned, re.S)
    if m_obj:
        try:
            return json.loads(m_obj.group(0))
        except Exception:
            pass
    m_arr = re.search(r"\[.*\]", cleaned, re.S)
    if m_arr:
        try:
            return {"articles": json.loads(m_arr.group(0))}
        except Exception:
            pass
    return None


def _call_gemini_editorial_batch(clusters_with_bodies, api_key):
    global _AI_LAST_ERROR, _AI_RAW_DEBUG

    cluster_blocks = []
    for idx, cl in enumerate(clusters_with_bodies, 1):
        lines = [f"### ONDERWERP {idx}"]
        for s_idx, src in enumerate(cl["sources"][:4], 1):
            body_txt = src.get("body") or src.get("summary") or "(Alleen kop beschikbaar.)"
            lines.append(f"Bron {s_idx} ({src['source']}): {src['title']}\nTekst: {body_txt}")
        cluster_blocks.append("\n".join(lines))

    prompt = (
        "Je bent een scherpe, zakelijke Nederlandse voetbaljournalist voor een Ajax-nieuwsapp.\n"
        "Schrijf voor ELK genummerd onderwerp hieronder een nieuwsbericht op basis van de aangeleverde bronnen.\n\n"
        "STRIKTE SCHRIJFREGELS:\n"
        "1. GEEN OPPUFFING OF CLICHÉS: Gebruik NOOIT vage standaardzinnen zoals 'zorgt voor veel gespreksstof', "
        "'legt de vinger op de zere plek', 'laat zich kritisch uit', 'opmerkelijk beeld' of 'zal de komende tijd moeten blijken'.\n"
        "2. ALLEEN HARDE FEITEN & CITATEN: Noem altijd het concrete 'wat' en 'waarom' uit de tekst (wat gebeurde er precies, welk bedrag, welke quote). "
        "Verzin NOOIT details die niet in de bron staan.\n"
        "3. GEEN HERHALING: De samenvatting en de eerste alinea mogen niet simpelweg de kop herhalen, maar moeten direct de inhoud en details geven.\n"
        "4. LENGTE NAAR INHOUD: Bevat de brontekst veel details? Schrijf dan 2 strakke alinea's (gescheiden door \\n\\n). "
        "Is er weinig tekst beschikbaar? Schrijf dan 1 korte, krachtige alinea van 2 tot 4 zinnen en blaas het NIET kunstmatig op.\n"
        "5. GEEN LEGE HULZEN: Als bij een onderwerp alleen een cliffhanger-kop staat (zoals '...in de 94ste minuut') en de brontekst bevat geen inhoudelijke uitleg over wat er gebeurde, "
        "SLA DAT ONDERWERP DAN OVER in de JSON-uitvoer in plaats van er een vaag verhaal omheen te verzinnen.\n\n"
        "Geef UITSLUITEND geldig JSON terug in deze exacte vorm:\n"
        '{"articles": [{"topic": 1, "headline": "Scherpe, feitelijke kop (max 90 tekens)", '
        '"summary": "Kern van het nieuws in 1 à 2 concrete zinnen zonder de kop te herhalen.", '
        '"body": "De inhoudelijke uitwerking (1 of 2 alinea\'s gescheiden door \\n\\n).", '
        '"category": "nieuws|transfer|wedstrijd|jong|jeugd|vrouwen"}]}\n\n'
        + "\n\n".join(cluster_blocks)
    )

    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.25,
            "maxOutputTokens": 4096,
            "responseMimeType": "application/json"
        }
    }

    models = ["gemini-3.6-flash", "gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-3.1-flash-lite"]
    last_err = ""
    for model in models:
        endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={urllib.parse.quote(api_key)}"
        req = urllib.request.Request(
            endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST"
        )
        try:
            with urllib.request.urlopen(req, timeout=45) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                candidates = data.get("candidates", [])
                if not candidates:
                    last_err = f"{model}: geen candidates in response"
                    continue
                parts = candidates[0].get("content", {}).get("parts", [])
                raw_text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
                if not raw_text:
                    raw_text = "".join(p.get("text", "") for p in parts)
                _AI_RAW_DEBUG = raw_text[:800]
                parsed = _parse_json_from_gemini(raw_text)
                if not parsed or not isinstance(parsed.get("articles"), list):
                    last_err = f"{model}: JSON parse mislukt"
                    continue
                _AI_LAST_ERROR = ""
                return parsed["articles"]
        except urllib.error.HTTPError as he:
            err_body = ""
            try:
                err_body = he.read().decode("utf-8", errors="replace")[:350]
            except Exception:
                pass
            last_err = f"{model} HTTP {he.code}: {err_body}"
            if he.code == 429:
                time.sleep(2)
            continue
        except Exception as e:
            last_err = f"{model}: {e}"
            continue

    _AI_LAST_ERROR = last_err
    return []


def _enrich_and_store_articles(force=False):
    global _AI_LAST_RUN, _AI_LAST_ERROR
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        _AI_LAST_ERROR = "GEMINI_API_KEY ontbreekt in Render Environment Variables"
        return

    if not _AI_WORKER_LOCK.acquire(blocking=False):
        return

    try:
        _AI_LAST_RUN = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        news_data = cached("all_news", 300, scrape_all_news)
        items = news_data.get("items", [])
        if not items:
            _AI_LAST_ERROR = "Geen bronberichten gevonden om samen te vatten"
            return

        clusters = _cluster_news_items(items)
        now = time.time()

        with _ARTICLE_LOCK:
            expired = [aid for aid, art in _ARTICLE_STORE.items() if now - art["created_ts"] > ARTICLE_TTL]
            for aid in expired:
                _ARTICLE_STORE.pop(aid, None)
                if aid in _ARTICLE_ORDER:
                    _ARTICLE_ORDER.remove(aid)
            existing_ids = set(_ARTICLE_STORE.keys())

        pending = []
        for cl in clusters:
            sig = "|".join(sorted(s["title"][:45].lower() for s in cl["items"]))
            aid = hashlib.sha1(sig.encode("utf-8")).hexdigest()[:12]
            if not force and aid in existing_ids:
                continue
            pending.append((aid, cl))

        if not pending:
            return

        batch_to_run = pending[:6]
        prepared = []
        for aid, cl in batch_to_run:
            enriched_sources = []
            best_img = ""
            for s in cl["items"][:4]:
                if s.get("image") and not best_img:
                    best_img = s["image"]
                body_txt, resolved_url, scraped_img = _extract_article_body(s["url"])
                if scraped_img and not best_img:
                    best_img = scraped_img
                rss_sum = s.get("summary", "")
                combined_body = body_txt if len(body_txt) >= len(rss_sum) else rss_sum
                enriched_sources.append({
                    "source": s["source"],
                    "title": s["title"],
                    "url": resolved_url or s["url"],
                    "time": s["time"],
                    "summary": rss_sum,
                    "body": combined_body
                })
            prepared.append({
                "aid": aid,
                "cluster": cl,
                "sources": enriched_sources,
                "image": best_img
            })

        ai_results = _call_gemini_editorial_batch(prepared, api_key)
        if not ai_results:
            return

        by_topic = {}
        for idx, res in enumerate(ai_results, 1):
            t_num = res.get("topic") if isinstance(res.get("topic"), int) else idx
            by_topic[t_num] = res

        for idx, item_prep in enumerate(prepared, 1):
            res = by_topic.get(idx)
            if not res:
                continue
            aid = item_prep["aid"]
            cl = item_prep["cluster"]
            enriched_sources = item_prep["sources"]
            article_obj = {
                "id": aid,
                "headline": res.get("headline") or cl["items"][0]["title"],
                "summary": res.get("summary") or "",
                "body": res.get("body") or res.get("summary") or "",
                "category": res.get("category") or "nieuws",
                "image": item_prep.get("image") or "",
                "time": cl["items"][0]["time"],
                "source_count": len(cl["items"]),
                "sources": [
                    {"name": s["source"], "title": s["title"], "url": s["url"]}
                    for s in enriched_sources
                ],
                "created_ts": time.time()
            }
            with _ARTICLE_LOCK:
                _ARTICLE_STORE[aid] = article_obj
                if aid in _ARTICLE_ORDER:
                    _ARTICLE_ORDER.remove(aid)
                _ARTICLE_ORDER.insert(0, aid)
                while len(_ARTICLE_ORDER) > MAX_STORED_ARTICLES:
                    old_id = _ARTICLE_ORDER.pop()
                    _ARTICLE_STORE.pop(old_id, None)
    finally:
        _AI_WORKER_LOCK.release()


def get_ai_articles():
    with _ARTICLE_LOCK:
        articles = [_ARTICLE_STORE[aid] for aid in _ARTICLE_ORDER if aid in _ARTICLE_STORE]

    if not articles:
        threading.Thread(target=_enrich_and_store_articles, daemon=True).start()

    return {
        "articles": articles,
        "ai_enabled": bool(os.environ.get("GEMINI_API_KEY", "").strip()),
        "last_error": _AI_LAST_ERROR,
        "last_run": _AI_LAST_RUN
    }


def _background_editorial_loop():
    time.sleep(3)
    while True:
        try:
            _enrich_and_store_articles()
        except Exception:
            pass
        time.sleep(15 * 60)


threading.Thread(target=_background_editorial_loop, daemon=True).start()


# ---------------------------------------------------------
# 3. EREDIVISIE STAND & TOPSCORERS (ESPN JSON + FALLBACK)
# ---------------------------------------------------------
def scrape_eredivisie_stand():
    rows = []
    # Bron 1: ESPN JSON API
    try:
        data = _fetch_json("https://site.api.espn.com/apis/v2/sports/soccer/ned.1/standings", timeout=8)
        children = data.get("children") or [data]
        entries = children[0].get("standings", {}).get("entries", [])
        for idx, entry in enumerate(entries, 1):
            team = entry.get("team", {})
            club = team.get("shortDisplayName") or team.get("displayName") or team.get("name") or ""
            stats = entry.get("stats", [])
            pos_str = _espn_stat(stats, "rank")
            pos = int(pos_str) if pos_str.isdigit() else idx
            gf = _espn_stat(stats, "pointsFor")
            ga = _espn_stat(stats, "pointsAgainst")
            rows.append({
                "pos": pos,
                "club": club,
                "gs": _espn_stat(stats, "gamesPlayed"),
                "w": _espn_stat(stats, "wins"),
                "g": _espn_stat(stats, "ties"),
                "v": _espn_stat(stats, "losses"),
                "pts": _espn_stat(stats, "points"),
                "goals": f"{gf}-{ga}",
                "ds": _espn_stat(stats, "pointDifferential"),
            })
    except Exception:
        pass

    if len(rows) >= 10:
        rows.sort(key=lambda r: r["pos"])
        return rows[:18]

    # Bron 2 (Fallback): Transfermarkt
    rows = []
    try:
        page = fetch_html("https://www.transfermarkt.nl/eredivisie/tabelle/wettbewerb/NL1/saison_id/2026", timeout=10)
        for tr in re.findall(r"<tr\b[^>]*>(.*?)</tr>", page, re.S | re.I):
            tds = [clean(td) for td in re.findall(r"<td\b[^>]*>(.*?)</td>", tr, re.S | re.I)]
            if len(tds) >= 9 and tds[0].isdigit():
                pos = int(tds[0])
                club = tds[2] if len(tds[1]) <= 2 else tds[1]
                if not club or club.lower() == "club":
                    continue
                rows.append({
                    "pos": pos,
                    "club": club,
                    "gs": tds[3],
                    "w": tds[4],
                    "g": tds[5],
                    "v": tds[6],
                    "pts": tds[9] if len(tds) > 9 else tds[8],
                    "goals": tds[7].replace(":", "-"),
                    "ds": tds[8] if len(tds) > 9 else "0",
                })
    except Exception:
        pass

    rows.sort(key=lambda r: r["pos"])
    return rows[:18]


def scrape_eredivisie_scorers():
    url = "https://www.transfermarkt.nl/eredivisie/torschuetzenliste/wettbewerb/NL1/saison_id/2026"
    page = fetch_html(url, timeout=12)
    scorers = []

    for tr in re.findall(r"<tr\b[^>]*>(.*?)</tr>", page, re.S | re.I):
        if "hauptlink" not in tr:
            continue
        tds = re.findall(r"<td\b[^>]*>(.*?)</td>", tr, re.S | re.I)
        if len(tds) < 6:
            continue

        rank_txt = clean(tds[0])
        rank = int(rank_txt) if rank_txt.isdigit() else len(scorers) + 1

        m_name = re.search(r'class=["\']hauptlink["\'][^>]*>.*?<a[^>]*>(.*?)</a>', tr, re.S | re.I)
        name = clean(m_name.group(1)) if m_name else ""
        if not name:
            continue

        club = ""
        for m_alt in re.finditer(r'<img[^>]+(?:alt|title)=["\']([^"\']+)["\']', tr, re.I):
            cand = clean(m_alt.group(1))
            if cand and cand.lower() != name.lower() and len(cand) > 2:
                club = cand
                break

        nums = [clean(td) for td in tds if clean(td).isdigit()]
        if len(nums) >= 2:
            goals = int(nums[-1])
            games = int(nums[-2])
            if goals > 0:
                scorers.append({
                    "rank": rank,
                    "name": name,
                    "club": club or "Eredivisie",
                    "games": games,
                    "goals": goals,
                    "ajax": "ajax" in club.lower()
                })

    seen = set()
    unique = []
    for s in scorers:
        key = s["name"].lower()
        if key not in seen:
            seen.add(key)
            unique.append(s)

    unique.sort(key=lambda x: (-x["goals"], x["games"]))
    for idx, s in enumerate(unique, 1):
        s["rank"] = idx
    return unique[:20]


# ---------------------------------------------------------
# 4. EREDIVISIE PROGRAMMA & LIVE TUSSENSTANDEN (ESPN JSON)
# ---------------------------------------------------------
def scrape_eredivisie_program():
    today = datetime.now(timezone.utc).date()
    start_d = (today - timedelta(days=7)).strftime("%Y%m%d")
    end_d = (today + timedelta(days=21)).strftime("%Y%m%d")
    all_matches = []
    seen = set()

    leagues = [
        ("ned.1", "Eredivisie"),
        ("uefa.europa.conf", "Conference League"),
        ("ned.cup", "KNVB Beker"),
    ]

    for slug, comp_label in leagues:
        try:
            url = f"https://site.api.espn.com/apis/site/v2/sports/soccer/{slug}/scoreboard?dates={start_d}-{end_d}&limit=100"
            data = _fetch_json(url, timeout=8)
            for ev in data.get("events", []):
                comp = (ev.get("competitions") or [{}])[0]
                competitors = comp.get("competitors") or []
                if len(competitors) < 2:
                    continue
                home_obj = next((c for c in competitors if c.get("homeAway") == "home"), competitors[0])
                away_obj = next((c for c in competitors if c.get("homeAway") == "away"), competitors[1])

                home = home_obj.get("team", {}).get("shortDisplayName") or home_obj.get("team", {}).get("displayName") or ""
                away = away_obj.get("team", {}).get("shortDisplayName") or away_obj.get("team", {}).get("displayName") or ""
                if slug != "ned.1" and "ajax" not in home.lower() and "ajax" not in away.lower():
                    continue

                raw_date = ev.get("date", "")
                date_str = raw_date[:10] if len(raw_date) >= 10 else ""
                time_str = ""
                if "T" in raw_date:
                    try:
                        dt_utc = datetime.fromisoformat(raw_date.replace("Z", "+00:00"))
                        dt_nl = dt_utc + timedelta(hours=1)
                        date_str = dt_nl.strftime("%Y-%m-%d")
                        time_str = dt_nl.strftime("%H:%M")
                    except Exception:
                        time_str = raw_date[11:16]

                st_type = (comp.get("status") or ev.get("status") or {}).get("type", {})
                st_state = st_type.get("state", "pre")
                detail = st_type.get("shortDetail") or st_type.get("detail") or ""

                if st_state == "post":
                    state = "finished"
                    status_label = "Eindstand"
                    score = f"{home_obj.get('score', '0')} - {away_obj.get('score', '0')}"
                elif st_state == "in":
                    state = "live"
                    status_label = detail or "Live"
                    score = f"{home_obj.get('score', '0')} - {away_obj.get('score', '0')}"
                else:
                    state = "scheduled"
                    status_label = ""
                    score = ""

                key = (date_str, home.lower(), away.lower())
                if key in seen:
                    continue
                seen.add(key)

                all_matches.append({
                    "date": date_str,
                    "time": time_str,
                    "competition": comp_label,
                    "home": home,
                    "away": away,
                    "state": state,
                    "score": score,
                    "status_label": status_label,
                    "ajax": ("ajax" in home.lower() or "ajax" in away.lower()),
                })
        except Exception:
            continue

    all_matches.sort(key=lambda x: (x["date"], x["time"] or "99:99"))
    return all_matches


# ---------------------------------------------------------
# 5. AJAX PROGRAMMA (ESPN JSON + FALLBACK)
# ---------------------------------------------------------
def scrape_ajax_matches():
    matches = []
    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    try:
        # ESPN Ajax team-id = 139
        data = _fetch_json("https://site.api.espn.com/apis/site/v2/sports/soccer/ned.1/teams/139/schedule", timeout=8)
        for ev in data.get("events", []):
            comp = (ev.get("competitions") or [{}])[0]
            competitors = comp.get("competitors") or []
            if len(competitors) < 2:
                continue
            home_obj = next((c for c in competitors if c.get("homeAway") == "home"), competitors[0])
            away_obj = next((c for c in competitors if c.get("homeAway") == "away"), competitors[1])
            home = home_obj.get("team", {}).get("shortDisplayName") or home_obj.get("team", {}).get("displayName") or ""
            away = away_obj.get("team", {}).get("shortDisplayName") or away_obj.get("team", {}).get("displayName") or ""

            raw_date = ev.get("date", "")
            date_str = raw_date[:10]
            time_str = ""
            if "T" in raw_date:
                try:
                    dt_utc = datetime.fromisoformat(raw_date.replace("Z", "+00:00"))
                    dt_nl = dt_utc + timedelta(hours=1)
                    date_str = dt_nl.strftime("%Y-%m-%d")
                    time_str = dt_nl.strftime("%H:%M")
                except Exception:
                    time_str = raw_date[11:16]

            if date_str >= today_str:
                league_name = (ev.get("league") or {}).get("name") or "Eredivisie"
                matches.append({
                    "date": date_str,
                    "time": time_str,
                    "competition": league_name,
                    "home": home,
                    "away": away,
                })
    except Exception:
        pass

    matches.sort(key=lambda x: (x["date"], x["time"] or "99:99"))
    return matches[:14]


# ---------------------------------------------------------
# 6. UEFA CONFERENCE LEAGUE STAND (ESPN JSON + FALLBACK)
# ---------------------------------------------------------
def scrape_conference_league_stand():
    rows = []
    try:
        data = _fetch_json("https://site.api.espn.com/apis/v2/sports/soccer/uefa.europa.conf/standings", timeout=8)
        children = data.get("children") or [data]
        entries = children[0].get("standings", {}).get("entries", [])
        for idx, entry in enumerate(entries, 1):
            team = entry.get("team", {})
            club = team.get("shortDisplayName") or team.get("displayName") or team.get("name") or ""
            stats = entry.get("stats", [])
            pos_str = _espn_stat(stats, "rank")
            pos = int(pos_str) if pos_str.isdigit() else idx
            rows.append({
                "pos": pos,
                "club": club,
                "played": int(_espn_stat(stats, "gamesPlayed") or 0),
                "w": int(_espn_stat(stats, "wins") or 0),
                "d": int(_espn_stat(stats, "ties") or 0),
                "l": int(_espn_stat(stats, "losses") or 0),
                "gf": int(_espn_stat(stats, "pointsFor") or 0),
                "ga": int(_espn_stat(stats, "pointsAgainst") or 0),
                "gd": _espn_stat(stats, "pointDifferential"),
                "pts": int(_espn_stat(stats, "points") or 0),
                "form": [],
            })
    except Exception:
        pass

    if rows:
        rows.sort(key=lambda r: r["pos"])
        return rows[:36]

    try:
        tm_url = "https://www.transfermarkt.nl/uefa-conference-league/tabelle/pokalwettbewerb/UCOL/saison_id/2026"
        page = fetch_html(tm_url, timeout=12)
        for tr in re.findall(r"<tr\b[^>]*>(.*?)</tr>", page, re.S | re.I):
            tds = [clean(td) for td in re.findall(r"<td\b[^>]*>(.*?)</td>", tr, re.S | re.I)]
            if len(tds) >= 9 and tds[0].isdigit():
                pos = int(tds[0])
                club = tds[2] if len(tds[1]) <= 2 else tds[1]
                if not club or club.lower() == "club":
                    continue
                gf, ga = (tds[7].split(":") + ["0"])[:2] if ":" in tds[7] else ("0", "0")
                rows.append({
                    "pos": pos,
                    "club": club,
                    "played": int(tds[3]) if tds[3].isdigit() else 0,
                    "w": int(tds[4]) if tds[4].isdigit() else 0,
                    "d": int(tds[5]) if tds[5].isdigit() else 0,
                    "l": int(tds[6]) if tds[6].isdigit() else 0,
                    "gf": int(gf) if gf.isdigit() else 0,
                    "ga": int(ga) if ga.isdigit() else 0,
                    "gd": tds[8],
                    "pts": int(tds[9]) if len(tds) > 9 and tds[9].isdigit() else 0,
                    "form": [],
                })
    except Exception:
        pass

    rows.sort(key=lambda r: r["pos"])
    return rows[:36]


# ---------------------------------------------------------
# 7. SELECTIE & STATISTIEKEN + BLESSURES (TRANSFERMARKT)
# ---------------------------------------------------------
def scrape_ajax_squad():
    url = "https://www.transfermarkt.nl/ajax-amsterdam/leistungsdaten/verein/610/reldata/%262026/plus/1"
    page = fetch_html(url, timeout=12)
    players = []

    for tr in re.findall(r"<tr\b[^>]*class=[\"'](?:odd|even)[\"'][^>]*>(.*?)</tr>", page, re.S | re.I):
        tds = re.findall(r"<td\b[^>]*>(.*?)</td>", tr, re.S | re.I)
        if len(tds) < 10:
            continue

        num_txt = clean(tds[0])
        num = num_txt if num_txt.isdigit() else "-"

        m_name = re.search(r'class=["\']hauptlink["\'][^>]*>.*?<a[^>]*>(.*?)</a>', tr, re.S | re.I)
        name = clean(m_name.group(1)) if m_name else ""
        if not name:
            continue

        row_low = clean(tr).lower()
        if "doelman" in row_low or "keeper" in row_low:
            pos = "Keeper"
        elif "verdediger" in row_low or "back" in row_low:
            pos = "Verdediger"
        elif "middenvelder" in row_low:
            pos = "Middenvelder"
        else:
            pos = "Aanvaller"

        def to_int(val):
            v = re.sub(r"[^\d]", "", clean(val))
            return int(v) if v else 0

        games = to_int(tds[4]) if len(tds) > 4 else 0
        goals = to_int(tds[5]) if len(tds) > 5 else 0
        assists = to_int(tds[6]) if len(tds) > 6 else 0
        yellow = to_int(tds[7]) if len(tds) > 7 else 0
        red = to_int(tds[9]) if len(tds) > 9 else 0
        minutes = to_int(tds[-1])

        players.append({
            "number": num,
            "name": name,
            "position": pos,
            "games": games,
            "goals": goals,
            "assists": assists,
            "yellow": yellow,
            "red": red,
            "minutes": minutes,
        })

    return {"players": players, "team_games": max((p["games"] for p in players), default=0)}


def scrape_ajax_injuries():
    url = "https://www.transfermarkt.nl/ajax-amsterdam/sperrenundverletzungen/verein/610"
    page = fetch_html(url, timeout=12)
    injuries = []

    for tr in re.findall(r"<tr\b[^>]*class=[\"'](?:odd|even)[\"'][^>]*>(.*?)</tr>", page, re.S | re.I):
        tds = re.findall(r"<td\b[^>]*>(.*?)</td>", tr, re.S | re.I)
        if len(tds) < 4:
            continue
        m_name = re.search(r'class=["\']hauptlink["\'][^>]*>.*?<a[^>]*>(.*?)</a>', tr, re.S | re.I)
        name = clean(m_name.group(1)) if m_name else ""
        if not name:
            continue
        reason = clean(tds[1]) or "Geblesseerd"
        until = clean(tds[-1]) or "Onbekend"
        injuries.append({
            "name": name,
            "reason": reason,
            "until": until,
        })

    return injuries


# ---------------------------------------------------------
# 8. TRANSFERGERUCHTEN (TRANSFERMARKT)
# ---------------------------------------------------------
def scrape_ajax_rumours():
    url = "https://www.transfermarkt.nl/ajax-amsterdam/geruechte/verein/610"
    page = fetch_html(url, timeout=12)
    incoming = []
    outgoing = []

    for tr in re.findall(r"<tr\b[^>]*class=[\"'](?:odd|even)[\"'][^>]*>(.*?)</tr>", page, re.S | re.I):
        tds = re.findall(r"<td\b[^>]*>(.*?)</td>", tr, re.S | re.I)
        if len(tds) < 5:
            continue

        m_name = re.search(r'class=["\']hauptlink["\'][^>]*>.*?<a[^>]*>(.*?)</a>', tr, re.S | re.I)
        name = clean(m_name.group(1)) if m_name else ""
        if not name:
            continue

        photo = ""
        m_img = re.search(r'<img[^>]+(?:data-src|src)=["\'](https://img\.a\.transfermarkt\.technology/portrait/[^"\']+)["\']', tr, re.I)
        if m_img:
            photo = m_img.group(1)

        clubs = []
        for a_m in re.finditer(r'<a[^>]+title=["\']([^"\']+)["\'][^>]*>\s*<img', tr, re.S | re.I):
            c = clean(a_m.group(1))
            if c and c.lower() != name.lower() and c not in clubs:
                clubs.append(c)

        other_club = next((c for c in clubs if "ajax" not in c.lower()), "Onbekende club")
        is_outgoing = any("ajax" in clean(td).lower() for td in tds[:4])

        market = "—"
        m_val = re.search(r"(\d+(?:,\d+)?\s*(?:mln\.|dzd\.)\s*€)", clean(tr), re.I)
        if m_val:
            market = m_val.group(1)

        rating = "—"
        m_pct = re.search(r"\b(\d{1,3}\s*%)", clean(tr))
        if m_pct:
            rating = m_pct.group(1)

        item = {
            "name": name,
            "club": other_club,
            "market": market,
            "rating": rating,
            "photo": photo,
            "date": "",
            "direction": "out" if is_outgoing else "in",
        }
        if is_outgoing:
            outgoing.append(item)
        else:
            incoming.append(item)

    return {"incoming": incoming[:15], "outgoing": outgoing[:15]}


# ---------------------------------------------------------
# FLASK ROUTES
# ---------------------------------------------------------
@app.route("/")
def index():
    return send_from_directory(".", "index.html")


@app.route("/api/news")
def api_news():
    return jsonify(cached("all_news", 300, scrape_all_news))


@app.route("/api/articles")
def api_articles():
    return jsonify(get_ai_articles())


@app.route("/api/reset-articles")
def api_reset_articles():
    with _ARTICLE_LOCK:
        _ARTICLE_STORE.clear()
        _ARTICLE_ORDER.clear()
    threading.Thread(target=lambda: _enrich_and_store_articles(force=True), daemon=True).start()
    return jsonify({"status": "reset_started", "version": VERSION})


@app.route("/api/stand")
def api_stand():
    return jsonify({"stand": cached("stand", 180, scrape_eredivisie_stand)})


@app.route("/api/eredivisie-scorers")
def api_eredivisie_scorers():
    return jsonify({"scorers": cached("scorers", 900, scrape_eredivisie_scorers)})


@app.route("/api/eredivisie-program")
def api_eredivisie_program():
    return jsonify({"matches": cached("knvb_program", 60, scrape_eredivisie_program)})


@app.route("/api/matches")
def api_matches():
    return jsonify({"matches": cached("ajax_matches", 600, scrape_ajax_matches)})


@app.route("/api/conference-stand")
def api_conference_stand():
    return jsonify({"stand": cached("conference", 900, scrape_conference_league_stand)})


@app.route("/api/squad")
def api_squad():
    return jsonify(cached("squad", 1800, scrape_ajax_squad))


@app.route("/api/injuries")
def api_injuries():
    return jsonify({"injuries": cached("injuries", 1800, scrape_ajax_injuries)})


@app.route("/api/rumours")
def api_rumours():
    return jsonify(cached("rumours", 1800, scrape_ajax_rumours))


@app.route("/api/debug")
def api_debug():
    with _ARTICLE_LOCK:
        count = len(_ARTICLE_STORE)
    return jsonify({
        "version": VERSION,
        "boot_time": BOOT_TIME,
        "gemini_key_present": bool(os.environ.get("GEMINI_API_KEY", "").strip()),
        "stored_articles": count,
        "last_run": _AI_LAST_RUN,
        "last_error": _AI_LAST_ERROR,
        "raw_preview": _AI_RAW_DEBUG,
    })


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)
