#!/usr/bin/env python3
"""Train and evaluate a publication-safe linear candidate ranker for M3.

Only candidate pairs from publication-level ``train`` splits are used to fit
the model. Regularization is selected by MRR@5 on ``valid`` publications.
Test features are scored once after selection and never used for fitting or
configuration selection. Outputs are a JSON model card, top-five predictions,
and an MRR@5 report under data/m3/.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import json
import math
from collections import defaultdict
from pathlib import Path
from typing import Any

import numpy as np


M3_DIR = Path("data/m3")
FEATURE_FILE = "candidate_feature_matrix.csv.gz"
FEATURES = [
    "exact_arxiv_id_match", "exact_doi_match", "title_token_jaccard",
    "title_token_dice", "title_content_containment", "title_char3_jaccard",
    "title_len_ratio", "author_surname_jaccard", "author_surname_containment",
    "first_author_match", "year_exact_match", "year_diff_abs",
    "year_preprint_lag_ok", "entry_is_bibitem", "entry_has_doi",
    "entry_has_arxiv_id", "entry_cited", "entry_citation_count", "num_candidates",
]
PREDICTION_FIELDS = [
    "arxiv_id", "partition", "citation_key", "groundtruth_arxiv_id",
    "cand_1", "cand_2", "cand_3", "cand_4", "cand_5",
]


def load_labels(root: Path) -> tuple[dict[tuple[str, str], str], dict[tuple[str, str], str]]:
    groundtruth: dict[tuple[str, str], str] = {}
    source: dict[tuple[str, str], str] = {}
    for filename in ("manual_labels.csv", "auto_labels.csv"):
        path = root / filename
        with path.open(encoding="utf-8-sig", newline="") as stream:
            for row in csv.DictReader(stream):
                key = (row["arxiv_id"], row["citation_key"])
                if key in source:
                    raise ValueError(f"Duplicate label key: {key}")
                groundtruth[key] = (row.get("groundtruth_arxiv_id") or "").strip()
                source[key] = row.get("label_source", "")
    return groundtruth, source


def read_summary(root: Path) -> dict[str, Any]:
    path = root / "feature_matrix_summary.json"
    if not path.is_file():
        raise FileNotFoundError(f"Missing {path}; build features first")
    return json.loads(path.read_text(encoding="utf-8"))


def load_pair_data(root: Path, partition: str) -> tuple[np.ndarray, np.ndarray, list[dict[str, Any]]]:
    """Load one split's compact feature matrix and grouped candidate metadata."""
    chunks_x: list[np.ndarray] = []
    chunks_y: list[np.ndarray] = []
    pending_x: list[list[float]] = []
    pending_y: list[int] = []
    row_count = 0
    groups: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None

    def flush_batch() -> None:
        if pending_x:
            chunks_x.append(np.asarray(pending_x, dtype=np.float32))
            chunks_y.append(np.asarray(pending_y, dtype=np.uint8))
            pending_x.clear()
            pending_y.clear()

    feature_file = root / FEATURE_FILE
    with gzip.open(feature_file, "rt", encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream)
        for row in reader:
            if row["partition"] != partition:
                continue
            key = (row["arxiv_id"], row["citation_key"])
            if current is None or current["key"] != key:
                if current is not None:
                    groups.append(current)
                current = {"key": key, "start": row_count, "ids": [],
                           "label_source": row["label_source"]}
            pending_x.append([float(row[name]) for name in FEATURES])
            pending_y.append(int(row["label"]))
            row_count += 1
            current["ids"].append(row["candidate_arxiv_id"])
            if len(pending_x) >= 8192:
                flush_batch()
        if current is not None:
            groups.append(current)
        flush_batch()
    if chunks_x:
        x = np.concatenate(chunks_x, axis=0)
        y = np.concatenate(chunks_y, axis=0)
    else:
        x = np.empty((0, len(FEATURES)), dtype=np.float32)
        y = np.empty((0,), dtype=np.uint8)
    return x, y, groups


def mrr5(scores: np.ndarray, groups: list[dict[str, Any]], groundtruth: dict[tuple[str, str], str]) -> dict[str, Any]:
    by_source: dict[str, list[float]] = defaultdict(list)
    all_scores: list[float] = []
    for group in groups:
        key = group["key"]
        gt = groundtruth.get(key, "")
        start = group["start"]
        ids = group["ids"]
        order = sorted(range(len(ids)), key=lambda i: (-float(scores[start + i]), ids[i]))[:5]
        reciprocal = 0.0
        if gt:
            for rank, i in enumerate(order, 1):
                if ids[i] == gt:
                    reciprocal = 1.0 / rank
                    break
        source = group["label_source"]
        by_source[source].append(reciprocal)
        all_scores.append(reciprocal)
    return {
        "entries": len(all_scores),
        "mrr_at_5": round(sum(all_scores) / len(all_scores), 6) if all_scores else 0.0,
        "by_label_source": {
            source: {
                "entries": len(values),
                "matched_entries": sum(value > 0 for value in values),
                "mrr_at_5": round(sum(values) / len(values), 6) if values else 0.0,
            }
            for source, values in sorted(by_source.items())
        },
    }


def fit_logistic_sgd(
    x: np.ndarray, y: np.ndarray, mean: np.ndarray, scale: np.ndarray,
    alpha: float, epochs: int, batch_size: int, seed: int,
) -> tuple[np.ndarray, float]:
    """Fit a class-balanced logistic scorer with mini-batch SGD."""
    if not len(y) or int(y.sum()) == 0:
        raise ValueError("Training split has no positive pair labels")
    z = (x - mean) / scale
    z = np.asarray(z, dtype=np.float32)
    n_pos = int(y.sum())
    n_neg = len(y) - n_pos
    w_pos = len(y) / (2.0 * n_pos)
    w_neg = len(y) / (2.0 * max(n_neg, 1))
    weights = np.where(y == 1, w_pos, w_neg).astype(np.float32)
    weights /= weights.mean()
    rng = np.random.default_rng(seed)
    weights_model = np.zeros(z.shape[1], dtype=np.float64)
    bias = 0.0
    step = 0
    for _ in range(epochs):
        order = rng.permutation(len(y))
        for begin in range(0, len(y), batch_size):
            idx = order[begin : begin + batch_size]
            xb = z[idx]
            yb = y[idx].astype(np.float64)
            sw = weights[idx].astype(np.float64)
            logits = np.clip(xb @ weights_model + bias, -30.0, 30.0)
            probs = 1.0 / (1.0 + np.exp(-logits))
            err = (probs - yb) * sw
            grad_w = (xb.T @ err) / max(len(idx), 1) + alpha * weights_model
            grad_b = float(err.mean())
            lr = 0.035 / math.sqrt(1.0 + step / 300.0)
            weights_model -= lr * grad_w
            bias -= lr * grad_b
            step += 1
    return weights_model, bias


def stream_predictions(
    root: Path, mean: np.ndarray, scale: np.ndarray,
    weights: np.ndarray, bias: float, groundtruth: dict[tuple[str, str], str],
    sources: dict[tuple[str, str], str], out_csv: Path,
) -> dict[str, Any]:
    """Score every labeled entry, write ranked top five and compute split MRR."""
    score_lists: dict[str, list[float]] = {"train": [], "valid": [], "test": []}
    counts: dict[str, dict[str, dict[str, float]]] = {
        part: defaultdict(lambda: {"sum_rr": 0.0, "entries": 0, "positive": 0})
        for part in score_lists
    }
    seen: set[tuple[str, str]] = set()
    out_csv.parent.mkdir(parents=True, exist_ok=True)
    with out_csv.open("w", encoding="utf-8", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=PREDICTION_FIELDS)
        writer.writeheader()
        with gzip.open(root / FEATURE_FILE, "rt", encoding="utf-8", newline="") as stream:
            reader = csv.DictReader(stream)
            current_key: tuple[str, str] | None = None
            current_part = ""
            candidate_ids: list[str] = []
            candidate_scores: list[float] = []

            def flush_group() -> None:
                nonlocal current_key, candidate_ids, candidate_scores
                if current_key is None:
                    return
                aid, key = current_key
                seen.add(current_key)
                order = sorted(range(len(candidate_ids)), key=lambda i: (-candidate_scores[i], candidate_ids[i]))
                top_ids = [candidate_ids[i] for i in order[:5]]
                top = top_ids + [""] * (5 - len(top_ids))
                gt = groundtruth.get(current_key, "")
                rr = 0.0
                if gt:
                    for rank, candidate_id in enumerate(top_ids, 1):
                        if candidate_id == gt:
                            rr = 1.0 / rank
                            break
                group = counts[current_part][sources[current_key]]
                group["entries"] += 1
                group["sum_rr"] += rr
                group["positive"] += int(bool(gt))
                writer.writerow({
                    "arxiv_id": aid,
                    "partition": current_part,
                    "citation_key": key,
                    "groundtruth_arxiv_id": gt,
                    **{f"cand_{i + 1}": top[i] for i in range(5)},
                })
                current_key = None
                candidate_ids = []
                candidate_scores = []

            for row in reader:
                key = (row["arxiv_id"], row["citation_key"])
                if current_key is None or key != current_key:
                    flush_group()
                    current_key = key
                    current_part = row["partition"]
                vector = np.asarray([float(row[name]) for name in FEATURES], dtype=np.float64)
                z = (vector - mean) / scale
                score = float(z @ weights + bias)
                candidate_ids.append(row["candidate_arxiv_id"])
                candidate_scores.append(score)
            flush_group()

        # Preserve a labeled entry even if its publication supplied no arXiv candidates.
        for key, source in sources.items():
            if key in seen:
                continue
            # With no candidate rows, partition is resolved from the split manifest.
            split_path = root / "publication_splits.csv"
            split_map = {r["arxiv_id"]: r["partition"] for r in csv.DictReader(split_path.open(encoding="utf-8-sig", newline=""))}
            part = split_map[key[0]]
            writer.writerow({"arxiv_id": key[0], "partition": part, "citation_key": key[1],
                             "groundtruth_arxiv_id": groundtruth[key], **{f"cand_{i}": "" for i in range(1, 6)}})
            counts[part][source]["entries"] += 1
            counts[part][source]["positive"] += int(bool(groundtruth[key]))

    report: dict[str, Any] = {}
    for part, by_source in counts.items():
        part_entries = sum(int(item["entries"]) for item in by_source.values())
        part_rr = sum(float(item["sum_rr"]) for item in by_source.values())
        report[part] = {
            "entries": part_entries,
            "mrr_at_5": round(part_rr / part_entries, 6) if part_entries else 0.0,
            "by_label_source": {
                source: {
                    "entries": int(item["entries"]),
                    "positive_groundtruth_entries": int(item["positive"]),
                    "mrr_at_5": round(float(item["sum_rr"]) / int(item["entries"]), 6) if item["entries"] else 0.0,
                }
                for source, item in sorted(by_source.items())
            },
        }
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--m3-dir", type=Path, default=M3_DIR)
    parser.add_argument("--epochs", type=int, default=5)
    parser.add_argument("--batch-size", type=int, default=16384)
    parser.add_argument("--seed", type=int, default=1206)
    args = parser.parse_args()
    root = args.m3_dir
    summary = read_summary(root)
    groundtruth, sources = load_labels(root)
    x_train, y_train, train_groups = load_pair_data(root, "train")
    x_valid, y_valid, valid_groups = load_pair_data(root, "valid")
    if not len(x_train) or not len(x_valid):
        raise SystemExit("Train and validation feature rows are required")
    if any(group["key"] not in groundtruth for group in train_groups + valid_groups):
        raise SystemExit("A train/validation feature group has no source label")
    mean = x_train.mean(axis=0, dtype=np.float64)
    scale = x_train.std(axis=0, dtype=np.float64)
    scale[scale < 1e-8] = 1.0

    configurations = []
    best: dict[str, Any] | None = None
    for alpha in (1e-5, 1e-4, 1e-3):
        weights, bias = fit_logistic_sgd(
            x_train, y_train, mean, scale, alpha, args.epochs,
            args.batch_size, args.seed,
        )
        valid_scores = ((x_valid - mean) / scale) @ weights + bias
        valid_metrics = mrr5(valid_scores, valid_groups, groundtruth)
        result = {"alpha": alpha, "epochs": args.epochs, "validation": valid_metrics}
        configurations.append(result)
        if best is None or valid_metrics["mrr_at_5"] > best["validation"]["mrr_at_5"]:
            best = {"alpha": alpha, "weights": weights, "bias": bias, "validation": valid_metrics}
        print(f"alpha={alpha:g} valid MRR@5={valid_metrics['mrr_at_5']:.6f}", flush=True)

    assert best is not None
    model_path = root / "ranker_model.json"
    model = {
        "model": "class-balanced logistic linear candidate ranker (mini-batch SGD)",
        "features": FEATURES,
        "training_partition": "train only",
        "selection_partition": "valid only",
        "test_used_for_selection": False,
        "seed": args.seed,
        "epochs": args.epochs,
        "batch_size": args.batch_size,
        "alpha_selected_on_validation_mrr_at_5": best["alpha"],
        "training_entries": len(train_groups),
        "training_candidate_pairs": len(y_train),
        "training_positive_pairs": int(y_train.sum()),
        "training_positive_fraction": round(float(y_train.mean()), 8),
        "standardization_mean_train_only": mean.tolist(),
        "standardization_scale_train_only": scale.tolist(),
        "weights": best["weights"].tolist(),
        "bias": float(best["bias"]),
        "validation_configurations": configurations,
    }
    model_path.write_text(json.dumps(model, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    report = {
        "metric": "MRR@5",
        "definition": "Mean reciprocal rank of the ground-truth arXiv candidate among the ranked top five; no-match entries contribute zero and remain in the denominator.",
        "test_used_for_training_or_selection": False,
        "validation_best_mrr_at_5": best["validation"]["mrr_at_5"],
        "splits": stream_predictions(
            root, mean, scale, best["weights"], best["bias"],
            groundtruth, sources, root / "predictions.csv",
        ),
        "selected_alpha": best["alpha"],
        "validation_configurations": configurations,
        "prediction_file": "data/m3/predictions.csv",
        "model_file": "data/m3/ranker_model.json",
        "feature_matrix_summary": summary,
    }
    report_path = root / "mrr5_report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"selected_alpha": best["alpha"], "validation_mrr_at_5": best["validation"]["mrr_at_5"], "test": report["splits"]["test"], "predictions": report["prediction_file"]}, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
