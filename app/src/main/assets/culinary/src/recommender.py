"""Подбор рецептов: каталог, признаки, ранжирование, диеты, случайный порядок.

Что здесь можно поменять руками (см. также README):
  SHUFFLE_RESULTS  — перемешивать ли рецепты при выводе (True/False)
  MODEL_WEIGHT     — доля нейросети в оценке (0 — только простая формула)
  heuristic_score  — веса простой формулы оценки
"""
import json
import random
from pathlib import Path

from src.diets import DietEngine

ROOT = Path(__file__).resolve().parents[1]
BUNDLED_DATA = ROOT / "data"
USER_DATA = ROOT / "user_data"          # сюда импортёр кладёт свою базу; она важнее встроенной
MODEL_PATH = ROOT / "models" / "recommender.pt"

SHUFFLE_RESULTS = True   # True: порядок рецептов в каждой группе случайный при каждом поиске
MODEL_WEIGHT = 0.35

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


# ---------------------------------------------------------------- каталог

def load_catalog():
    """Продукты и рецепты: из user_data (после импорта), иначе из data."""
    d = USER_DATA if (USER_DATA / "products.json").exists() and (USER_DATA / "recipes.json").exists() else BUNDLED_DATA
    products = json.loads((d / "products.json").read_text(encoding="utf-8"))
    recipes = json.loads((d / "recipes.json").read_text(encoding="utf-8"))
    product_ids = {int(p["product_id"]) for p in products}
    for recipe in recipes:
        unknown = set(map(int, recipe["ingredients"])) - product_ids
        if unknown:
            raise ValueError(f"Recipe {recipe['recipe_id']} has unknown product IDs: {sorted(unknown)}")
    return products, recipes


# ---------------------------------------------------------------- признаки и оценка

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


# ---------------------------------------------------------------- рекомендатель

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
    def __init__(self, use_model=True):
        self.products, self.recipes = load_catalog()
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
