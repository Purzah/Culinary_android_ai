"""Fetch image, cooking time and steps from a recipe's source page (Povarenok.ru).

Order of sources: JSON-LD Recipe -> schema.org microdata -> Povarenok layout
(.cooking-bl blocks, "Время приготовления") -> og:image. Results are cached in
user_data/details_cache.json so each page is downloaded once.
"""
import json, re, threading, time
from pathlib import Path
from urllib.parse import urljoin
from urllib.request import Request, urlopen
from bs4 import BeautifulSoup

CACHE = Path(__file__).resolve().parents[1] / "user_data" / "details_cache.json"
UA = "Mozilla/5.0 (compatible; CulinaryAI/7.0)"
_lock = threading.Lock()
_sem = threading.Semaphore(3)  # be polite: max 3 parallel requests
_cache = json.loads(CACHE.read_text(encoding="utf-8")) if CACHE.exists() else {}


def decode_html(raw: bytes, content_type: str):
    """Декодирует HTML по кодировке из заголовка ответа, иначе utf-8."""
    match = re.search(r"charset\s*=\s*[\"']?([\w.-]+)", content_type, re.I)
    try:
        return raw.decode(match.group(1) if match else "utf-8"), match.group(1) if match else "utf-8"
    except (LookupError, UnicodeDecodeError):
        return raw.decode("utf-8", errors="replace"), "utf-8 (fallback)"


def iso_minutes(v):
    """'PT1H30M' -> 90."""
    m = re.match(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?", str(v or "").strip(), re.I)
    if not m or not any(m.groups()):
        return None
    d, h, mi = (int(x or 0) for x in m.groups())
    return d * 1440 + h * 60 + mi


def ru_minutes(text):
    """'1 ч 30 мин' / '45 минут' -> minutes."""
    h = re.search(r"(\d+)\s*ч", text)
    mi = re.search(r"(\d+)\s*мин", text)
    total = (int(h.group(1)) * 60 if h else 0) + (int(mi.group(1)) if mi else 0)
    return total or None


def _img(el, base):
    if el is None:
        return None
    for k in ("content", "src", "data-src", "href"):
        if el.get(k):
            return urljoin(base, el[k])
    inner = el.find("img")
    return _img(inner, base) if inner and inner is not el else None


def _jsonld_recipe(soup):
    for tag in soup.find_all("script", type=re.compile("ld\\+json", re.I)):
        try:
            stack = [json.loads(tag.string or "")]
        except ValueError:
            continue
        while stack:
            o = stack.pop()
            if isinstance(o, list):
                stack += o
            elif isinstance(o, dict):
                t = o.get("@type", "")
                if "recipe" in str(t).lower():
                    return o
                stack += [v for v in o.values() if isinstance(v, (dict, list))]
    return None


def parse(html, url):
    soup = BeautifulSoup(html, "html.parser")
    image, minutes, steps = None, None, []

    r = _jsonld_recipe(soup)
    if r:
        img = r.get("image")
        img = img[0] if isinstance(img, list) and img else img
        image = img.get("url") if isinstance(img, dict) else img
        minutes = iso_minutes(r.get("totalTime")) or iso_minutes(r.get("cookTime"))
        ins = r.get("recipeInstructions") or []
        for s in ins if isinstance(ins, list) else [ins]:
            text = s.get("text") if isinstance(s, dict) else str(s)
            si = s.get("image") if isinstance(s, dict) else None
            if text and text.strip():
                steps.append({"text": text.strip(), "image": si if isinstance(si, str) else None})

    if not image:
        image = _img(soup.find(itemprop="image"), url)
    if not minutes:
        t = soup.find(itemprop=re.compile("^(totalTime|cookTime)$", re.I))
        if t:
            minutes = iso_minutes(t.get("datetime") or t.get("content")) or ru_minutes(t.get_text(" "))
    if not minutes:
        m = re.search(r"Время приготовления:?\s*([^\n<]{1,40})", soup.get_text("\n"))
        minutes = ru_minutes(m.group(1)) if m else None

    if not steps:  # Povarenok layout: one .cooking-bl per step (text + photo)
        for bl in soup.select(".cooking-bl"):
            text = " ".join(p.get_text(" ", strip=True) for p in bl.find_all("p")) or bl.get_text(" ", strip=True)
            if text:
                steps.append({"text": text, "image": _img(bl.find("img"), url)})
    if not steps:  # plain microdata
        for el in soup.find_all(itemprop=re.compile("^recipeInstructions$", re.I)):
            items = el.find_all(["li", "p"]) or [el]
            for it in items:
                text = it.get_text(" ", strip=True)
                if text:
                    steps.append({"text": text, "image": _img(it.find("img"), url)})
    if not image:
        og = soup.find("meta", property="og:image")
        image = og.get("content") if og else None

    return {"image": image, "minutes": minutes, "steps": steps, "source_url": url}


def get_details(url):
    with _lock:
        if url in _cache:
            return _cache[url]
    try:
        with _sem:
            req = Request(url, headers={"User-Agent": UA, "Accept": "text/html"})
            with urlopen(req, timeout=15) as resp:
                html, _ = decode_html(resp.read(), resp.headers.get("Content-Type", ""))
            time.sleep(0.3)
        data = parse(html, url)
    except Exception as e:  # network error: don't cache, show source link
        return {"image": None, "minutes": None, "steps": [], "source_url": url, "error": str(e)}
    with _lock:
        _cache[url] = data
        CACHE.parent.mkdir(exist_ok=True)
        CACHE.write_text(json.dumps(_cache, ensure_ascii=False, indent=1), encoding="utf-8")
    return data
