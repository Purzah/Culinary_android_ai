"""Culinary AI — подбор рецептов по продуктам. Весь код проекта в этом файле.

  python main.py              окно приложения на компьютере
  python main.py --phone      то же + доступ с телефона по домашнему Wi-Fi
  python main.py --browser    открыть во вкладке браузера
  python main.py --server     только сервер, без окна
  python main.py --cli        консольный режим
  python main.py --train      обучить нейросеть (нужен torch) -> models/recommender.pt
  python main.py --eval       проверить нейросеть
  python main.py --diets-report [id ...]   что скрывают диеты

На телефоне (Pydroid 3 / Termux) просто запустите этот файл: flask и beautifulsoup4 доустановятся сами.

Разделы файла: 1 настройки · 2 диеты · 3 база рецептов (из recipes-2.txt) · 4 подбор ·
5 страница рецепта · 6 обучение · 7 консоль · 8 сервер · 9 окно и запуск.
"""
import argparse
import ast
import atexit
import collections
import csv
import hashlib
import io
import json
import os
import random
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path
from urllib.parse import urljoin
from urllib.request import Request, urlopen


def _ensure(module, package):
    try:
        __import__(module)
    except ImportError:
        print(f"Устанавливаю {package}…")
        subprocess.check_call([sys.executable, "-m", "pip", "install", package])


_ensure("flask", "flask")
_ensure("bs4", "beautifulsoup4")

from bs4 import BeautifulSoup  # noqa: E402
from flask import Flask, jsonify, request, abort, Response, send_from_directory  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402


# ============================================================ 1. настройки

def _find_root():
    """Папка проекта (где лежит recipes-2.txt). В Pydroid __file__ бывает не тот — ищем запасными путями."""
    candidates = []
    if "__file__" in globals():
        candidates.append(Path(__file__).resolve().parent)
    if sys.argv and sys.argv[0]:
        candidates.append(Path(sys.argv[0]).resolve().parent)
    candidates.append(Path.cwd())
    for c in candidates:
        if (c / "recipes-2.txt").exists() or (c / "data" / "diets.json").exists():
            return c
    return candidates[0]


ROOT = _find_root()
TITLE = "Culinary AI"
BUNDLED_DATA = ROOT / "data"            # diets.json: диеты и группы продуктов
USER_DATA = ROOT / "user_data"          # всё, что программа создаёт сама (можно удалять)
SOURCE = ROOT / "recipes-2.txt"         # ИСТОЧНИК рецептов: замените файл — при запуске база обновится
CATALOG = USER_DATA / "catalog.json"    # собранная из источника база (создаётся автоматически)
DETAILS_CACHE = USER_DATA / "details_cache.json"
MODEL_PATH = ROOT / "models" / "recommender.pt"

SHUFFLE_RESULTS = True   # True: порядок рецептов в каждой группе случайный при каждом поиске
MODEL_WEIGHT = 0.35      # доля нейросети в оценке (0 — только простая формула)
CATALOG_VERSION = 1      # увеличьте, если меняете правила импорта: база пересоберётся
UA = "Mozilla/5.0 (compatible; CulinaryAI/7.0)"
IS_ANDROID = "ANDROID_ROOT" in os.environ or "com.termux" in os.environ.get("PREFIX", "")


def _read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_json(path, data, indent=None):
    """Атомарная запись: при сбое старый файл остаётся целым."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=indent), encoding="utf-8")
    tmp.replace(path)


# ============================================================ 2. диеты
# Данные — в data/diets.json (код менять не нужно). Свои диеты: user_data/diets.json (тот же формат),
# они дополняют встроенные и переопределяют их по id.

def _norm(text):
    return str(text).lower().replace("ё", "е").strip()


def load_config(dirs=None):
    """Возвращает (kinds, groups, diets): объединённые данные из всех папок. Ошибки в JSON -> ValueError."""
    dirs = list(dirs) if dirs is not None else [BUNDLED_DATA, USER_DATA]
    kinds, groups, diets = {}, {}, {}
    for d in dirs:
        cfg = _read_json(Path(d) / "diets.json")
        for g in cfg.get("groups", []):
            groups[g["id"]] = g
        kinds.update(cfg.get("kinds", {}))
        for diet in cfg.get("diets", []):
            diets[diet["id"]] = diet
    for diet in diets.values():
        for key in ("id", "name"):
            if not diet.get(key):
                raise ValueError(f"В диете {diet!r} нет поля {key!r}")
        missing = [g for g in diet.get("exclude_groups", []) if g not in groups]
        if missing:
            raise ValueError(f"Диета {diet['id']!r}: нет групп {missing} в diets.json")
        if diet.get("kind", "lifestyle") not in kinds:
            raise ValueError(f"Диета {diet['id']!r}: неизвестный kind {diet.get('kind')!r} (см. \"kinds\")")
    return kinds, groups, diets


def _matches(name, keywords, not_keywords, exact):
    n = _norm(name)
    if n in exact:
        return True
    if any(_norm(k) in n for k in not_keywords):
        return False
    return any(_norm(k) in n for k in keywords)


class DietEngine:
    def __init__(self, products, dirs=None):
        self.kinds, self.groups, self.diets = load_config(dirs)
        self.products = {int(p["product_id"]): p["name"] for p in products}
        # product_id -> {group_id: "sure" | "maybe"}
        self.membership = {pid: self._classify(name) for pid, name in self.products.items()}

    def _classify(self, name):
        result = {}
        for gid, g in self.groups.items():
            nk = g.get("not_keywords", [])
            if _matches(name, g.get("keywords", []), nk, {_norm(x) for x in g.get("products", [])}):
                result[gid] = "sure"
            elif _matches(name, g.get("maybe_keywords", []), nk,
                          {_norm(x) for x in g.get("maybe_products", [])}):
                result[gid] = "maybe"
        return result

    def check(self, diet_ids):
        """Проверяет id диет; возвращает список без повторов в исходном порядке."""
        ids = list(dict.fromkeys(diet_ids or []))
        unknown = [d for d in ids if d not in self.diets]
        if unknown:
            raise ValueError(f"Неизвестные диеты: {unknown}")
        return ids

    def blocked(self, diet_ids):
        """{product_id: [названия диет, которые его скрывают]}."""
        out = {}
        for did in self.check(diet_ids):
            diet = self.diets[did]
            strict = bool(diet.get("strict", False))
            extra = {_norm(x) for x in diet.get("exclude_products", [])}
            for pid, name in self.products.items():
                member = self.membership[pid]
                hit = any(member.get(g) == "sure" or (strict and member.get(g) == "maybe")
                          for g in diet.get("exclude_groups", []))
                if hit or _norm(name) in extra:
                    out.setdefault(pid, []).append(diet["name"])
        return out

    def describe(self):
        """Список диет для интерфейса."""
        result = []
        for diet in self.diets.values():
            names = [self.groups[g]["name"] for g in diet.get("exclude_groups", [])]
            result.append({
                "id": diet["id"],
                "name": diet["name"],
                "kind": diet.get("kind", "lifestyle"),
                "description": diet.get("description", ""),
                "excludes": names,
                "blocked_count": len(self.blocked([diet["id"]])),
            })
        return result


def diets_report(ids):
    products, recipes = load_catalog()
    engine = DietEngine(products)
    if ids:
        for did in ids:
            blocked = engine.blocked([did])
            print(f"\n{engine.diets[did]['name']}: скрыто {len(blocked)} из {len(products)} продуктов")
            for pid in sorted(blocked, key=lambda x: engine.products[x]):
                print("  -", engine.products[pid])
        return
    print(f"{'диета':<46}{'продуктов скрыто':>17}{'рецептов осталось':>19}")
    for d in engine.describe():
        blocked = engine.blocked([d["id"]])
        left = sum(1 for r in recipes if not set(r["ingredients"]) & set(blocked))
        print(f"{d['name'][:44]:<46}{len(blocked):>17}{left:>12} / {len(recipes)}")


# ============================================================ 3. база рецептов (recipes-2.txt)
# Формат строки источника (CSV): ссылка, название, "{'Продукт': 'количество', ...}".
# При каждом запуске считается хэш recipes-2.txt; если файл изменился — база user_data/catalog.json
# собирается заново, так что приложение всегда видит все рецепты из файла.
# Названия и количества сохраняются как есть (без синонимов). Рецепты с алкоголем не берутся.

_ALCOHOL_WORDS = {"вино", "вина", "ром", "джин", "пиво", "пива", "сидр", "кагор", "херес", "саке",
                  "сакэ", "мартини", "марсала", "мадера"}
_ALCOHOL_PREFIXES = ("водк", "коньяк", "ликер", "ликёр", "виски", "шампанск", "самогон", "наливк",
                     "настойк", "текил", "бренди", "портвейн", "кальвадос", "абсент", "глинтвейн",
                     "амаретто", "вермут", "игрист")


def is_alcohol(name):
    for word in re.findall(r"[a-zа-яё]+", str(name).lower()):
        word = word.replace("ё", "е")
        if word in _ALCOHOL_WORDS or word.startswith(tuple(p.replace("ё", "е") for p in _ALCOHOL_PREFIXES)):
            return True
    return False


def parse_source(path):
    """Читает файл источника. Возвращает (записи, предупреждения). Плохие строки пропускаются с предупреждением."""
    text = Path(path).read_text(encoding="utf-8-sig")
    records, warnings, seen = [], [], set()
    reader = csv.reader(io.StringIO(text, newline=""))
    for row in reader:
        line = reader.line_num
        if not row or not "".join(row).strip():
            continue
        if len(row) != 3:
            warnings.append(f"строка {line}: ожидалось 3 поля, получено {len(row)} — пропущена")
            continue
        url, title, raw = (x.strip() for x in row)
        if "povarenok.ru/recipes/show/" not in url:
            warnings.append(f"строка {line}: неожиданный адрес источника — пропущена")
            continue
        if url in seen:
            warnings.append(f"строка {line}: повтор рецепта {url} — пропущена")
            continue
        try:
            ingredients = ast.literal_eval(raw)
        except (ValueError, SyntaxError):
            warnings.append(f"строка {line}: не удалось прочитать список ингредиентов — пропущена")
            continue
        if not isinstance(ingredients, dict):
            warnings.append(f"строка {line}: ингредиенты должны быть словарём — пропущена")
            continue
        ingredients = {str(k).strip(): (None if v is None else str(v)) for k, v in ingredients.items() if str(k).strip()}
        if not ingredients or not title:
            warnings.append(f"строка {line}: нет названия или ингредиентов — пропущена")
            continue
        seen.add(url)
        records.append({"source_row": line, "source_url": url, "title": title, "ingredients": ingredients})
    return records, warnings


def build_catalog(records):
    """(продукты, рецепты, число исключённых из-за алкоголя)."""
    included = [r for r in records if not any(is_alcohol(n) for n in r["ingredients"])]
    names = sorted({n for r in included for n in r["ingredients"]}, key=str.casefold)
    ids = {n: i for i, n in enumerate(names, start=1)}
    products = [{"product_id": ids[n], "name": n} for n in names]
    recipes = []
    for recipe_id, rec_ in enumerate(included, start=1):
        quantities = rec_["ingredients"]
        recipes.append({
            "recipe_id": recipe_id,
            "title": rec_["title"],
            "title_original": rec_["title"],
            "description": "",
            "ingredients": [ids[n] for n in quantities],
            "ingredient_lines": [n if q is None else f"{n} — {q}" for n, q in quantities.items()],
            "ingredient_quantities": quantities,
            "steps": [],
            "cooking_time": 0,
            "servings": None,
            "tags": [],
            "source_url": rec_["source_url"],
            "image_url": None,
            "source_metadata": {
                "source": "Povarenok.ru",
                "source_row": rec_["source_row"],
                "content_policy": "show source link; do not copy full page content",
            },
        })
    return products, recipes, len(records) - len(included)


def load_catalog(source=None, cache=None):
    """Продукты и рецепты. Если recipes-2.txt изменился с прошлого запуска — база пересобирается."""
    source, cache = Path(source or SOURCE), Path(cache or CATALOG)
    if source.exists():
        digest = f"{hashlib.sha256(source.read_bytes()).hexdigest()}:v{CATALOG_VERSION}"
        data = _read_json(cache)
        if data.get("source_hash") != digest or not data.get("recipes"):
            records, warnings = parse_source(source)
            products, recipes, excluded = build_catalog(records)
            if not recipes:
                raise ValueError(f"В {source.name} не найдено ни одного подходящего рецепта.\n" + "\n".join(warnings))
            data = {"source_hash": digest, "source_file": source.name, "products": products, "recipes": recipes,
                    "report": {"records": len(records), "recipes": len(recipes), "products": len(products),
                               "excluded_alcohol": excluded, "warnings": warnings}}
            try:
                _write_json(cache, data, indent=1)
            except OSError as e:
                print(f"Не удалось сохранить базу ({e}); работаю без сохранения.")
            print(f"База обновлена из {source.name}: рецептов {len(recipes)}, продуктов {len(products)}"
                  + (f", с алкоголем пропущено {excluded}" if excluded else ""))
            for w in warnings:
                print("  предупреждение:", w)
    elif cache.exists():
        print(f"Файл {source.name} не найден — использую сохранённую базу.")
        data = _read_json(cache)
    else:
        raise FileNotFoundError(f"Не найден файл рецептов: {source}")
    products, recipes = data["products"], data["recipes"]
    product_ids = {int(p["product_id"]) for p in products}
    for recipe in recipes:
        unknown = set(map(int, recipe["ingredients"])) - product_ids
        if unknown:
            raise ValueError(f"Recipe {recipe['recipe_id']} has unknown product IDs: {sorted(unknown)}")
    return products, recipes


# ============================================================ 4. подбор рецептов

FEATURE_NAMES = [
    "selected_coverage",   # доля выбранных продуктов, которые нужны рецепту
    "recipe_coverage",     # доля продуктов рецепта, которые уже есть
    "missing_ratio",       # доля продуктов рецепта, которых не хватает
    "matched_ratio",       # дублирует recipe_coverage (оставлено для совместимости с моделью)
    "recipe_size_norm",
    "selected_size_norm",
    "time_norm",
    "has_any_match",
]


def feature_vector(selected_ids, recipe, max_time=180):
    selected = set(map(int, selected_ids))
    needed = set(map(int, recipe["ingredients"]))
    matched = selected & needed
    selected_coverage = len(matched) / max(1, len(selected))
    recipe_coverage = len(matched) / max(1, len(needed))
    return [
        selected_coverage,
        recipe_coverage,
        1.0 - recipe_coverage,
        recipe_coverage,
        min(len(needed), 30) / 30.0,
        min(len(selected), 30) / 30.0,
        min(max(int(recipe.get("cooking_time", 0)), 0), max_time) / max_time,
        1.0 if matched else 0.0,
    ]


def heuristic_score(features):
    """Простая оценка: важнее использовать то, что есть; бонус за мало докупки."""
    selected_coverage, recipe_coverage, missing_ratio = features[:3]
    return 0.60 * selected_coverage + 0.40 * recipe_coverage - 0.12 * missing_ratio


def missing_and_matched(selected_ids, recipe):
    selected, needed = set(map(int, selected_ids)), set(map(int, recipe["ingredients"]))
    return sorted(selected & needed), sorted(needed - selected)


def build_ranker(n_features):
    """Маленькая нейросеть (нужен torch; импорт внутри, чтобы без torch всё работало)."""
    from torch import nn

    class Ranker(nn.Module):
        def __init__(self, n):
            super().__init__()
            self.net = nn.Sequential(nn.Linear(n, 32), nn.ReLU(), nn.Dropout(0.10),
                                     nn.Linear(32, 16), nn.ReLU(),
                                     nn.Linear(16, 1), nn.Sigmoid())

        def forward(self, x):
            return self.net(x).squeeze(1)

    return Ranker(n_features)


def _shuffle_by_matches(items):
    """Сначала рецепты с большим числом совпавших продуктов; внутри группы с одинаковым числом — случайный порядок."""
    groups = {}
    for item in items:
        groups.setdefault(len(item["matched_ingredients"]), []).append(item)
    result = []
    for count in sorted(groups, reverse=True):
        group = groups[count]
        random.shuffle(group)
        result.extend(group)
    return result


class RecipeRecommender:
    def __init__(self, use_model=True, source=None, cache=None):
        self.products, self.recipes = load_catalog(source, cache)
        self.names = {int(p["product_id"]): p["name"] for p in self.products}
        self.diet_engine = DietEngine(self.products)
        self.model = None
        if use_model and MODEL_PATH.exists():
            try:
                import torch
                self.model = build_ranker(len(FEATURE_NAMES))
                self.model.load_state_dict(torch.load(MODEL_PATH, map_location="cpu", weights_only=True))
                self.model.eval()
            except Exception:
                self.model = None   # нет torch или модель не подошла — работаем по простой формуле

    def allowed_products(self, diets=None):
        """Продукты каталога без тех, что запрещены выбранными диетами."""
        blocked = self.diet_engine.blocked(diets)
        return [p for p in self.products if int(p["product_id"]) not in blocked]

    def recommend(self, selected_ingredients, max_cooking_time=None, limit=10, diets=None, shuffle=None):
        selected = sorted(set(map(int, selected_ingredients)))
        unknown = set(selected) - set(self.names)
        if unknown:
            raise ValueError(f"Unknown product IDs: {sorted(unknown)}")
        # Диеты: запрещённые продукты выбрать нельзя, рецепты с ними не показываем.
        blocked = self.diet_engine.blocked(diets)
        ignored = [pid for pid in selected if pid in blocked]
        selected = [pid for pid in selected if pid not in blocked]
        hidden_by_diet = 0
        candidates = []
        if self.model is not None:
            import torch
        for recipe in self.recipes:
            if max_cooking_time is not None and recipe["cooking_time"] > int(max_cooking_time):
                continue
            features = feature_vector(selected, recipe)
            matched, missing = missing_and_matched(selected, recipe)
            if not matched:
                continue
            if blocked and any(int(i) in blocked for i in recipe["ingredients"]):
                hidden_by_diet += 1
                continue
            baseline = max(0.0, min(1.0, heuristic_score(features)))
            score = baseline
            if self.model is not None:
                with torch.no_grad():
                    learned = float(self.model(torch.tensor([features], dtype=torch.float32)).item())
                score = (1 - MODEL_WEIGHT) * baseline + MODEL_WEIGHT * learned
            candidates.append({
                "recipe_id": recipe["recipe_id"],
                "title": recipe["title"],
                "score": round(score, 4),
                "matched_ingredients": matched,
                "matched_names": [self.names[x] for x in matched],
                "missing_ingredients": missing,
                "missing_names": [self.names[x] for x in missing],
                "cooking_time": recipe["cooking_time"],
                "servings": recipe["servings"],
                "steps": recipe["steps"],
                "tags": recipe["tags"],
                "ingredient_lines": recipe.get("ingredient_lines", []),
                "description": recipe.get("description", ""),
                "source_url": recipe.get("source_url", ""),
                "image_url": recipe.get("image_url"),
            })
        candidates.sort(key=lambda x: (x["score"], len(x["matched_ingredients"])), reverse=True)
        for rank, item in enumerate(candidates, 1):   # rank = место по релевантности (до перемешивания)
            item["rank"] = rank
        ready = [x for x in candidates if not x["missing_ingredients"]]
        need = [x for x in candidates if x["missing_ingredients"]]
        if SHUFFLE_RESULTS if shuffle is None else shuffle:
            ready = _shuffle_by_matches(ready)
            need = _shuffle_by_matches(need)
        return {
            "selected_ingredients": selected,
            "ready_now": ready[:limit],
            "need_to_buy": need[:limit],
            "diets": self.diet_engine.check(diets),
            "ignored_products": [self.names[pid] for pid in ignored],
            "hidden_by_diet": hidden_by_diet,
            "ranking": "hybrid" if self.model is not None else "heuristic_fallback",
            "shuffled": bool(SHUFFLE_RESULTS if shuffle is None else shuffle),
            "score_note": "Оценка относительная: это не вероятность того, что пользователю понравится рецепт."
        }


# ============================================================ 5. страница рецепта (фото, время, шаги)
# Порядок источников: JSON-LD Recipe -> microdata -> вёрстка Povarenok (.cooking-bl) -> og:image.
# Страница скачивается ТОЛЬКО по запросу интерфейса, один раз на рецепт:
#   get_preview(url) — фото и время для карточки в списке (зовётся для карточек на экране и пары рядов ниже);
#   get_details(url) — то же + шаги (зовётся только при открытии карточки рецепта).
# На диск (user_data/details_cache.json) превью пишется без шагов, шаги добавляются после открытия рецепта.

_lock = threading.Lock()
_sem = threading.Semaphore(3)  # вежливо: не больше 3 параллельных запросов
_details_cache = _read_json(DETAILS_CACHE)
_pages = collections.OrderedDict()   # недавно скачанные страницы целиком: открытие карточки не качает их заново
_PAGES_KEEP = 100
_url_locks = {}                      # один url — одна загрузка, даже если просят превью и рецепт одновременно
_save_timer = None


def _flush_cache():
    global _save_timer
    with _lock:
        _save_timer = None
        snapshot = dict(_details_cache)
    try:
        _write_json(DETAILS_CACHE, snapshot, indent=1)
    except OSError:
        pass


def _save_cache_later(delay=5.0):
    """Сохраняем кеш не после каждой страницы, а раз в несколько секунд (файл со временем становится большим)."""
    global _save_timer
    with _lock:
        if _save_timer is not None:
            return
        _save_timer = threading.Timer(delay, _flush_cache)
        _save_timer.daemon = True
        _save_timer.start()


atexit.register(_flush_cache)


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

    if not steps:  # Povarenok: один .cooking-bl на шаг (текст + фото)
        for bl in soup.select(".cooking-bl"):
            text = " ".join(p.get_text(" ", strip=True) for p in bl.find_all("p")) or bl.get_text(" ", strip=True)
            if text:
                steps.append({"text": text, "image": _img(bl.find("img"), url)})
    if not steps:  # обычная microdata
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


def _page(url):
    """Скачивает и разбирает страницу рецепта (сеть). Параллельные запросы к одному url ждут одну загрузку."""
    with _lock:
        lock = _url_locks.setdefault(url, threading.Lock())
    try:
        with lock:
            with _lock:
                if url in _pages:
                    _pages.move_to_end(url)
                    return _pages[url]
            with _sem:
                req = Request(url, headers={"User-Agent": UA, "Accept": "text/html"})
                with urlopen(req, timeout=15) as resp:
                    html, _ = decode_html(resp.read(), resp.headers.get("Content-Type", ""))
                time.sleep(0.3)
            data = parse(html, url)
            with _lock:
                _pages[url] = data
                while len(_pages) > _PAGES_KEEP:
                    _pages.popitem(last=False)
            return data
    finally:
        with _lock:
            _url_locks.pop(url, None)


def get_preview(url):
    """Фото и время для карточки в списке. Шаги наружу не отдаём."""
    with _lock:
        cached = _details_cache.get(url)
    if cached:
        return {"image": cached.get("image"), "minutes": cached.get("minutes")}
    try:
        data = _page(url)
    except Exception as e:  # ошибка сети: не кешируем, интерфейс попробует позже
        return {"image": None, "minutes": None, "error": str(e)}
    with _lock:
        _details_cache.setdefault(url, {"image": data["image"], "minutes": data["minutes"], "source_url": url})
    _save_cache_later()
    return {"image": data["image"], "minutes": data["minutes"]}


def get_details(url):
    """Полные данные рецепта (с шагами) — только при открытии карточки."""
    with _lock:
        cached = _details_cache.get(url)
    if cached and "steps" in cached:
        return cached
    try:
        data = _page(url)
    except Exception as e:  # ошибка сети: не кешируем, показываем ссылку на источник
        return {"image": None, "minutes": None, "steps": [], "source_url": url, "error": str(e)}
    with _lock:
        _details_cache[url] = data
    _save_cache_later()
    return data


# ============================================================ 6. обучение нейросети (нужен torch)
# Метки автоматические (из heuristic_score): модель лишь повторяет простую формулу, качество для
# реальных пользователей не измеряет. Признаки не зависят от конкретных рецептов, поэтому после
# замены recipes-2.txt переобучать модель не обязательно.

def make_examples(seed=42, variants_per_recipe=2):
    products, recipes = load_catalog()
    universe = [int(p["product_id"]) for p in products]
    rng = random.Random(seed)
    rows = []
    for recipe in recipes:
        needed = set(map(int, recipe["ingredients"]))
        for _ in range(variants_per_recipe):
            # Имитируем разные наборы продуктов; лишние продукты учат модель штрафовать плохие совпадения.
            keep = rng.uniform(0.25, 1.0)
            selected = {x for x in needed if rng.random() < keep}
            distractors = [x for x in universe if x not in needed]
            if distractors:
                selected.update(rng.sample(distractors, k=min(rng.randint(0, 3), len(distractors))))
            if not selected:
                selected.add(rng.choice(universe))
            features = feature_vector(selected, recipe)
            rows.append((features, round(max(0.0, min(1.0, heuristic_score(features))), 6)))
    rng.shuffle(rows)
    return rows


def _examples_tensors(seed=42):
    import torch
    rows = make_examples(seed)
    return (torch.tensor([r[0] for r in rows], dtype=torch.float32),
            torch.tensor([r[1] for r in rows], dtype=torch.float32))


def train(epochs=100, batch_size=32, seed=42):
    import torch
    from torch import nn
    from torch.utils.data import DataLoader, TensorDataset
    random.seed(seed)
    torch.manual_seed(seed)
    x, y = _examples_tensors(seed)
    if len(x) < 10:
        raise RuntimeError("Недостаточно обучающих примеров.")
    order = torch.randperm(len(x))
    split = max(1, int(len(x) * 0.8))
    tr, va = order[:split], order[split:]
    loader = DataLoader(TensorDataset(x[tr], y[tr]), batch_size=batch_size, shuffle=True)
    model = build_ranker(len(FEATURE_NAMES))
    opt = torch.optim.AdamW(model.parameters(), lr=1e-3, weight_decay=1e-4)
    loss_fn = nn.MSELoss()
    for epoch in range(1, epochs + 1):
        model.train()
        total = 0.0
        for xb, yb in loader:
            opt.zero_grad()
            loss = loss_fn(model(xb), yb)
            loss.backward()
            opt.step()
            total += loss.item() * len(xb)
        if epoch == 1 or epoch % 20 == 0 or epoch == epochs:
            model.eval()
            with torch.no_grad():
                val = loss_fn(model(x[va]), y[va]).item() if len(va) else 0.0
            print(f"epoch={epoch:03d} train_mse={total / len(tr):.5f} val_mse={val:.5f}")
    MODEL_PATH.parent.mkdir(exist_ok=True)
    torch.save(model.state_dict(), MODEL_PATH)
    print(f"Модель сохранена: {MODEL_PATH}")


def evaluate():
    import torch
    if not MODEL_PATH.exists():
        raise SystemExit("Сначала обучите модель: python main.py --train")
    x, y = _examples_tensors()
    model = build_ranker(len(FEATURE_NAMES))
    model.load_state_dict(torch.load(MODEL_PATH, map_location="cpu", weights_only=True))
    model.eval()
    with torch.no_grad():
        pred = model(x)
    print(f"MSE: {torch.mean((pred - y) ** 2).item():.5f}  MAE: {torch.mean(torch.abs(pred - y)).item():.5f}")
    print("Это совпадение с автоматическими метками, а не качество для пользователей.")


# ============================================================ 7. консольный режим

def _list_text(value):
    if value is None:
        return []
    if isinstance(value, list):
        return [str(x) for x in value if str(x).strip()]
    if isinstance(value, str):
        return [value] if value.strip() else []
    return [str(value)]


def _print_recipe(recipe, index):
    print(f"\n{index}. {recipe.get('title', 'Без названия')}")
    print(f"   Время: {recipe.get('cooking_time') or '—'} мин. | Порции: {recipe.get('servings') or '—'}")
    if recipe.get('score') is not None:
        print(f"   Оценка соответствия: {recipe['score']:.0%}")
    tags = _list_text(recipe.get('tags'))
    if tags:
        print("   Категории: " + ", ".join(tags))
    matched = _list_text(recipe.get('matched_names'))
    missing = _list_text(recipe.get('missing_names'))
    if matched:
        print("   Уже есть: " + ", ".join(matched))
    if missing:
        print("   Нужно докупить: " + ", ".join(missing))
    lines = _list_text(recipe.get('ingredient_lines'))
    if lines:
        print("   Ингредиенты:")
        for line in lines:
            print(f"     • {line}")
    if recipe.get('description'):
        print("   Описание: " + str(recipe['description']))
    if recipe.get("source_url"):
        print("   Источник и полная инструкция: " + str(recipe["source_url"]))
    steps = _list_text(recipe.get('steps'))
    if steps:
        print("   Приготовление:")
        for n, step in enumerate(steps, 1):
            print(f"     {n}. {step}")


def print_recommendations(result):
    print("\n" + "=" * 58)
    print("                 РЕКОМЕНДАЦИИ CULINARY AI")
    print("=" * 58)
    for title, key, empty in (
            ("МОЖНО ПРИГОТОВИТЬ ИЗ ВЫБРАННЫХ ПРОДУКТОВ", "ready_now",
             "Подходящих рецептов, для которых хватает всех продуктов, не найдено."),
            ("РЕЦЕПТЫ, ДЛЯ КОТОРЫХ НЕ ХВАТАЕТ ПРОДУКТОВ", "need_to_buy",
             "Рецептов с недостающими продуктами не найдено.")):
        print("\n" + title)
        items = result.get(key, [])
        for i, recipe in enumerate(items, 1):
            _print_recipe(recipe, i)
        if not items:
            print("  " + empty)
        print("\n" + "-" * 58)
    print(result.get('score_note', ''))


def choose_diets(engine):
    print("Диеты (необязательно):")
    items = list(engine.diets.values())
    for i, d in enumerate(items, 1):
        print(f'{i:>3}: {d["name"]} — {d.get("description", "")}')
    raw = input("\nНомера диет через запятую (Enter — без ограничений): ").strip()
    try:
        return [items[int(x) - 1]["id"] for x in raw.split(",") if x.strip()]
    except (ValueError, IndexError):
        print("Ошибка: нужны номера из списка. Продолжаю без диет.")
        return []


def cli():
    recommender = RecipeRecommender()
    diets = choose_diets(recommender.diet_engine)
    print("\nДоступные продукты:")
    for p in recommender.allowed_products(diets):
        print(f'{p["product_id"]:>3}: {p["name"]}')
    raw = input("\nВведите ID имеющихся продуктов через запятую: ").strip()
    try:
        selected = [int(x.strip()) for x in raw.split(",") if x.strip()]
    except ValueError:
        print("Ошибка: вводите только числовые ID через запятую.")
        return
    result = recommender.recommend(selected, diets=diets)
    if result["ignored_products"]:
        print("Не учтены из-за диеты:", ", ".join(result["ignored_products"]))
    print_recommendations(result)


# ============================================================ 8. сервер (интерфейс — в web/)

app = Flask(__name__, root_path=str(ROOT), static_folder="web/static", static_url_path="/static")
rec = RecipeRecommender()
by_id = {r["recipe_id"]: r for r in rec.recipes}


def _diet_ids():
    """?diets=a,b -> список id."""
    return [x for x in request.args.get("diets", "").split(",") if x.strip()]


@app.get("/")
def index():
    return send_from_directory("web", "index.html")


@app.get("/manifest.webmanifest")
def manifest():
    return send_from_directory("web", "manifest.webmanifest", mimetype="application/manifest+json")


@app.get("/api/info")
def info():
    return jsonify(title=TITLE, lan_url=app.config.get("LAN_URL"))


@app.get("/api/diets")
def diets():
    eng = rec.diet_engine
    return jsonify(kinds=eng.kinds, diets=eng.describe())


@app.get("/api/products")
def products():
    try:
        return jsonify(rec.allowed_products(_diet_ids()))
    except ValueError as e:
        return jsonify(error=str(e)), 400


@app.post("/api/recommend")
def recommend():
    body = request.get_json(silent=True) or {}
    try:
        return jsonify(rec.recommend(body.get("products", []), limit=30, diets=body.get("diets", [])))
    except ValueError as e:
        return jsonify(error=str(e)), 400


@app.get("/api/preview/<int:rid>")
def preview(rid):
    """Фото и время для карточки в списке (без шагов)."""
    r = by_id.get(rid) or abort(404)
    return jsonify(**get_preview(r["source_url"]))


@app.get("/api/recipe/<int:rid>")
def recipe(rid):
    r = by_id.get(rid) or abort(404)
    d = get_details(r["source_url"])
    return jsonify(title=r["title"], ingredient_lines=r["ingredient_lines"], **d)


@app.get("/img")
def img():
    """Прокси картинок (сайты часто блокируют показ без Referer)."""
    url = request.args.get("u", "")
    if not url.startswith("https://") or "povarenok.ru" not in url.split("/")[2]:
        abort(400)
    req = Request(url, headers={"User-Agent": UA, "Referer": "https://www.povarenok.ru/"})
    try:
        with urlopen(req, timeout=15) as r:
            return Response(r.read(), mimetype=r.headers.get("Content-Type", "image/jpeg"),
                            headers={"Cache-Control": "max-age=604800"})
    except Exception:
        abort(502)


# ============================================================ 9. окно и запуск

class WindowApi:
    """Методы, доступные из страницы внутри окна (pywebview)."""
    def open_external(self, url):
        if str(url).startswith("https://www.povarenok.ru/"):
            webbrowser.open(url)


def lan_ip():
    """IP компьютера в домашней сети (пакеты при этом не отправляются)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            return s.getsockname()[0]
    except OSError:
        try:
            return socket.gethostbyname(socket.gethostname())
        except OSError:
            return None


def free_port(preferred, host):
    for port in [preferred] + list(range(preferred + 1, preferred + 20)):
        with socket.socket() as s:
            try:
                s.bind((host, port))
                return port
            except OSError:
                continue
    raise RuntimeError("Не нашёл свободный порт")


def find_app_browser():
    """Chrome/Edge для режима «окно приложения» (без вкладок и адресной строки)."""
    candidates = []
    if sys.platform.startswith("win"):
        for base in filter(None, (os.environ.get("PROGRAMFILES"), os.environ.get("PROGRAMFILES(X86)"),
                                  os.environ.get("LOCALAPPDATA"))):
            candidates += [Path(base) / "Microsoft/Edge/Application/msedge.exe",
                           Path(base) / "Google/Chrome/Application/chrome.exe"]
    elif sys.platform == "darwin":
        candidates += [Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
                       Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge")]
    for exe in candidates:
        if exe.exists():
            return str(exe)
    for name in ("microsoft-edge", "google-chrome", "chromium", "chromium-browser", "chrome"):
        if shutil.which(name):
            return shutil.which(name)
    return None


def open_in_browser(url):
    """Открывает адрес в браузере (в Termux — через termux-open-url)."""
    if shutil.which("termux-open-url"):
        subprocess.Popen(["termux-open-url", url])
    else:
        webbrowser.open(url)


def open_window(url):
    """Открывает окно приложения. Возвращает True, если окно было и закрыто."""
    try:
        import webview  # pywebview: родное окно ОС
    except ImportError:
        webview = None
    if webview:
        try:
            webview.create_window(TITLE, url, width=1100, height=780, min_size=(380, 560), js_api=WindowApi())
            # private_mode=False + storage_path: выбранные диеты запоминаются между запусками
            webview.start(private_mode=False, storage_path=str(USER_DATA / "webview"))
            return True
        except Exception as e:
            print(f"Родное окно не открылось ({e}), пробую Chrome/Edge…")
    exe = find_app_browser()
    if exe:
        profile = USER_DATA / "window_profile"  # отдельный профиль: процесс живёт, пока открыто окно
        profile.mkdir(parents=True, exist_ok=True)
        started = time.time()
        proc = subprocess.Popen([exe, f"--app={url}", "--window-size=1100,780",
                                 f"--user-data-dir={profile}", "--no-first-run",
                                 "--no-default-browser-check"])
        proc.wait()
        return time.time() - started > 3  # быстрый выход = окно передали уже запущенному браузеру
    return False


def main(argv=None):
    ap = argparse.ArgumentParser(description=TITLE)
    ap.add_argument("--phone", action="store_true", help="разрешить доступ с телефона по Wi-Fi")
    ap.add_argument("--browser", action="store_true", help="открыть во вкладке браузера")
    ap.add_argument("--server", action="store_true", help="только сервер, без окна")
    ap.add_argument("--port", type=int, default=5000)
    ap.add_argument("--cli", action="store_true", help="консольный режим")
    ap.add_argument("--train", action="store_true", help="обучить нейросеть (нужен torch)")
    ap.add_argument("--eval", action="store_true", help="проверить нейросеть (нужен torch)")
    ap.add_argument("--diets-report", nargs="*", metavar="ID", help="что скрывают диеты (все или перечисленные)")
    args = ap.parse_args(argv)

    if args.cli:
        return cli()
    if args.train:
        return train()
    if args.eval:
        return evaluate()
    if args.diets_report is not None:
        return diets_report(args.diets_report)

    host = "0.0.0.0" if (args.phone or args.server) else "127.0.0.1"
    port = free_port(args.port, host)
    local_url = f"http://127.0.0.1:{port}"
    if host == "0.0.0.0":
        ip = lan_ip()
        if ip:
            app.config["LAN_URL"] = f"http://{ip}:{port}"

    server = make_server(host, port, app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"{TITLE}: {local_url}")
    if app.config.get("LAN_URL"):
        print(f"С телефона (в той же Wi-Fi сети): {app.config['LAN_URL']}")
        print("Если не открывается — разрешите Python в брандмауэре Windows для частных сетей.")

    try:
        if args.server:
            print("Сервер работает. Остановить: Ctrl+C")
        elif args.browser or IS_ANDROID:
            open_in_browser(local_url)
            print(f"Если страница не открылась сама, откройте в браузере адрес {local_url}")
            print("Остановить: Ctrl+C")
        elif open_window(local_url):
            return  # окно закрыто — выходим вместе с сервером
        else:
            print("Не нашёл способ открыть окно — открываю в браузере. Остановить: Ctrl+C")
            open_in_browser(local_url)
        threading.Event().wait()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()


if __name__ == "__main__":
    main()
