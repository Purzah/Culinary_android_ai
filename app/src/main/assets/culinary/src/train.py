"""Обучение и проверка маленькой модели-ранжировщика (нужен torch). Необязательно: без модели работает простая формула.

  python -m src.train           — создаёт обучающие примеры и обучает модель -> models/recommender.pt
  python -m src.train --eval    — считает ошибку модели на тех же примерах

Метки автоматические (из heuristic_score), поэтому модель лишь повторяет простую формулу и качество
для реальных пользователей не измеряет. Нужна для демонстрации и как заготовка под настоящие оценки.
"""
import json
import random
import sys
from pathlib import Path

from src.recommender import (FEATURE_NAMES, MODEL_PATH, build_ranker, feature_vector,
                             heuristic_score, load_catalog)

EXAMPLES = Path(__file__).resolve().parents[1] / "data" / "training_data.jsonl"


def make_examples(seed=42, variants_per_recipe=2):
    products, recipes = load_catalog()
    universe = [int(p["product_id"]) for p in products]
    rng = random.Random(seed)
    rows = []
    for recipe in recipes:
        needed = set(map(int, recipe["ingredients"]))
        for _ in range(variants_per_recipe):
            # Имитируем разные наборы продуктов; часть лишних продуктов учит модель штрафовать плохие совпадения.
            keep = rng.uniform(0.25, 1.0)
            selected = {x for x in needed if rng.random() < keep}
            distractors = [x for x in universe if x not in needed]
            if distractors:
                selected.update(rng.sample(distractors, k=min(rng.randint(0, 3), len(distractors))))
            if not selected:
                selected.add(rng.choice(universe))
            features = feature_vector(selected, recipe)
            rows.append({"features": features,
                         "target": round(max(0.0, min(1.0, heuristic_score(features))), 6)})
    rng.shuffle(rows)
    EXAMPLES.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return rows


def load_examples():
    import torch
    rows = [json.loads(x) for x in EXAMPLES.read_text(encoding="utf-8").splitlines() if x.strip()]
    return (torch.tensor([r["features"] for r in rows], dtype=torch.float32),
            torch.tensor([r["target"] for r in rows], dtype=torch.float32))


def train(epochs=100, batch_size=32, seed=42):
    import torch
    from torch import nn
    from torch.utils.data import DataLoader, TensorDataset
    random.seed(seed)
    torch.manual_seed(seed)
    make_examples(seed=seed)
    x, y = load_examples()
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
    if not EXAMPLES.exists() or not MODEL_PATH.exists():
        raise SystemExit("Сначала обучите модель: python -m src.train")
    x, y = load_examples()
    model = build_ranker(len(FEATURE_NAMES))
    model.load_state_dict(torch.load(MODEL_PATH, map_location="cpu", weights_only=True))
    model.eval()
    with torch.no_grad():
        pred = model(x)
    print(f"MSE: {torch.mean((pred - y) ** 2).item():.5f}  MAE: {torch.mean(torch.abs(pred - y)).item():.5f}")
    print("Это совпадение с автоматическими метками, а не качество для пользователей.")


if __name__ == "__main__":
    evaluate() if "--eval" in sys.argv else train()
