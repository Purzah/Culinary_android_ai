"""Import the Russian Povarenok export into the persistent local catalog.

Ingredient names and quantities are preserved exactly. No synonym mapping or
name normalization is performed. Records containing alcoholic ingredients are
excluded from this teen-oriented demo dataset.
"""
from __future__ import annotations

import argparse
import ast
import csv
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "user_data"
EXPECTED_SOURCE_ROWS = 68
# One-based rows in the supplied recipes-2.txt that contain alcoholic drinks
# or cooking wine. Keep this explicit so a changed source file fails safely.
EXCLUDED_SOURCE_ROWS = {5, 8, 15, 20, 61, 64}


def load_source(path: Path):
    records = []
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        for row_number, row in enumerate(csv.reader(f), start=1):
            if not row:
                continue
            if len(row) != 3:
                raise ValueError(f"Строка {row_number}: ожидалось 3 поля, получено {len(row)}")
            url, title, ingredients_raw = row
            if "povarenok.ru/recipes/show/" not in url:
                raise ValueError(f"Строка {row_number}: неожиданный адрес источника")
            try:
                ingredients = ast.literal_eval(ingredients_raw)
            except (ValueError, SyntaxError) as exc:
                raise ValueError(f"Строка {row_number}: не удалось прочитать список ингредиентов") from exc
            if not isinstance(ingredients, dict) or not ingredients:
                raise ValueError(f"Строка {row_number}: ингредиенты должны быть непустым словарём")
            records.append({
                "source_row": row_number,
                "source_url": url.strip(),
                "title": title.strip(),
                "ingredients": {str(k).strip(): v for k, v in ingredients.items()},
            })
    if len(records) != EXPECTED_SOURCE_ROWS:
        raise ValueError(
            f"Ожидалось {EXPECTED_SOURCE_ROWS} записей, найдено {len(records)}. "
            "Проверьте исходный файл и обновите контрольный список строк."
        )
    return records


def build_catalog(records):
    included = [r for r in records if r["source_row"] not in EXCLUDED_SOURCE_ROWS]
    product_names = sorted(
        {name for r in included for name in r["ingredients"] if name},
        key=str.casefold,
    )
    product_ids = {name: i for i, name in enumerate(product_names, start=1)}
    products = [{"product_id": product_ids[name], "name": name} for name in product_names]

    recipes = []
    for recipe_id, record in enumerate(included, start=1):
        quantities = record["ingredients"]
        recipes.append({
            "recipe_id": recipe_id,
            "title": record["title"],
            "title_original": record["title"],
            "description": "",
            "ingredients": [product_ids[name] for name in quantities],
            "ingredient_lines": [
                name if quantity is None else f"{name} — {quantity}"
                for name, quantity in quantities.items()
            ],
            "ingredient_quantities": quantities,
            "steps": [],
            "cooking_time": 0,
            "servings": None,
            "tags": [],
            "source_url": record["source_url"],
            "image_url": None,
            "source_metadata": {
                "source": "Povarenok.ru",
                "source_row": record["source_row"],
                "instructions_status": "not_fetched",
                "image_status": "not_fetched",
                "content_policy": "show source link; do not copy full page content",
            },
        })
    return products, recipes


def import_file(input_path: Path):
    records = load_source(input_path)
    products, recipes = build_catalog(records)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    (DATA_DIR / "products.json").write_text(
        json.dumps(products, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (DATA_DIR / "recipes.json").write_text(
        json.dumps(recipes, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    report = {
        "input_file": input_path.name,
        "input_records": len(records),
        "imported_recipes": len(recipes),
        "unique_products": len(products),
        "excluded_records": len(EXCLUDED_SOURCE_ROWS),
        "excluded_source_rows": sorted(EXCLUDED_SOURCE_ROWS),
        "ingredient_occurrences": sum(len(r["ingredients"]) for r in recipes),
        "quantities_missing": sum(
            value is None for r in recipes for value in r["ingredient_quantities"].values()
        ),
        "matching_policy": "exact ingredient names; no synonym dictionary or normalization",
        "page_content": "not copied; original source URL is retained",
    }
    (DATA_DIR / "database_manifest.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return report


def main():
    parser = argparse.ArgumentParser(description="Импорт русскоязычного набора рецептов")
    parser.add_argument("--input", required=True, help="Путь к recipes-2.txt")
    args = parser.parse_args()
    report = import_file(Path(args.input).expanduser().resolve())
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print("Постоянная база сохранена в user_data/products.json и user_data/recipes.json")


if __name__ == "__main__":
    main()
