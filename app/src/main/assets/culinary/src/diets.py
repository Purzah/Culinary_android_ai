"""Диеты: какие продукты скрывать и какие рецепты не показывать.

Данные лежат в одном JSON, код менять не нужно: data/diets.json
(группы продуктов — молочное, глютен, мясо…; диеты = набор исключаемых групп).
Свои диеты и группы можно положить в user_data/diets.json (тот же формат):
они дополняют встроенные и переопределяют их по совпадающему id.

Проверка из консоли:
  python -m src.diets            — сколько продуктов/рецептов остаётся при каждой диете
  python -m src.diets vegan      — какие продукты скрывает диета и почему
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUNDLED_DATA = ROOT / "data"
USER_DATA = ROOT / "user_data"


def _norm(text):
    return str(text).lower().replace("ё", "е").strip()


def _read(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def load_config(dirs=None):
    """Возвращает (kinds, groups, diets): объединённые данные из всех папок.

    Позднее переопределяет раннее по id. Ошибки в JSON (дубли, ссылка на
    несуществующую группу) сразу бросают ValueError с понятным текстом.
    """
    dirs = list(dirs) if dirs is not None else [BUNDLED_DATA, USER_DATA]
    kinds, groups, diets = {}, {}, {}
    for d in dirs:
        d = Path(d)
        cfg = _read(d / "diets.json")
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


def _report(argv):
    from src.recommender import load_catalog
    products, recipes = load_catalog()
    engine = DietEngine(products)
    if argv:
        for did in argv:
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


if __name__ == "__main__":
    _report(sys.argv[1:])
