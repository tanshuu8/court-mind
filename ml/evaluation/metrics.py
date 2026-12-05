"""
CourtMind ML — evaluation/metrics.py

Comprehensive evaluation for both Priority 1 (Classification) and
Priority 2 (Regression) tasks.
"""

from typing import Any, Dict, Optional
import numpy as np
from sklearn.metrics import (
    accuracy_score, balanced_accuracy_score,
    classification_report, confusion_matrix, log_loss,
    mean_absolute_error, mean_squared_error, r2_score,
)


TARGET_NAMES = ["Low Risk", "Medium Risk", "High Risk"]


def evaluate_classifier(
    y_true: Any, y_pred: Any, y_prob: Optional[Any] = None
) -> Dict[str, Any]:
    """
    Returns a dict of Priority 1 metrics:
    - accuracy, balanced_accuracy
    - macro / weighted F1
    - per-class precision / recall / F1 / support
    - confusion matrix
    - log_loss (if probabilities provided)
    """
    report = classification_report(
        y_true, y_pred, target_names=TARGET_NAMES, output_dict=True, zero_division=0
    )
    metrics: Dict[str, Any] = {
        "accuracy": float(accuracy_score(y_true, y_pred)),
        "balanced_accuracy": float(balanced_accuracy_score(y_true, y_pred)),
        "macro_f1": float(report["macro avg"]["f1-score"]),
        "weighted_f1": float(report["weighted avg"]["f1-score"]),
        "confusion_matrix": confusion_matrix(y_true, y_pred).tolist(),
        "per_class": {
            "low":    report["Low Risk"],
            "medium": report["Medium Risk"],
            "high":   report["High Risk"],
        },
    }
    if y_prob is not None:
        try:
            metrics["log_loss"] = float(log_loss(y_true, y_prob))
        except Exception:
            pass
    return metrics


def evaluate_regressor(y_true: Any, y_pred: Any) -> Dict[str, float]:
    """
    Returns a dict of Priority 2 metrics:
    - r2_score, mae_days, mae_months, rmse_days, median_ae_days
    - within_30_days_pct, within_60_days_pct  (accuracy bands)
    """
    errors = np.abs(np.array(y_true) - np.array(y_pred))
    return {
        "r2_score":           float(r2_score(y_true, y_pred)),
        "mae_days":           float(mean_absolute_error(y_true, y_pred)),
        "mae_months":         round(float(mean_absolute_error(y_true, y_pred)) / 30.4, 2),
        "rmse_days":          float(np.sqrt(mean_squared_error(y_true, y_pred))),
        "median_ae_days":     float(np.median(errors)),
        "within_30_days_pct": float(np.mean(errors <= 30) * 100),
        "within_60_days_pct": float(np.mean(errors <= 60) * 100),
    }


def print_report(class_m: Dict, reg_m: Dict, class_name: str = "", reg_name: str = "") -> None:
    """Prints a formatted dual-task performance report to stdout."""
    sep = "=" * 68
    print(f"\n{sep}")
    print("       COURTMIND  —  DUAL-TASK  MODEL  PERFORMANCE  REPORT")
    print(sep)

    print(f"\n  PRIORITY 1  |  Case Delay Risk Classification")
    if class_name:
        print(f"  Model       :  {class_name}")
    print(f"  Accuracy    :  {class_m['accuracy']*100:.2f}%  "
          f"(Balanced: {class_m['balanced_accuracy']*100:.2f}%)")
    print(f"  Macro F1    :  {class_m['macro_f1']:.4f}")
    print(f"  Weighted F1 :  {class_m['weighted_f1']:.4f}")
    if "log_loss" in class_m:
        print(f"  Log-Loss    :  {class_m['log_loss']:.4f}")
    print("  Per-Class:")
    for tier, d in class_m["per_class"].items():
        print(f"    {tier.upper():6s}  Precision {d['precision']:.3f} | "
              f"Recall {d['recall']:.3f} | F1 {d['f1-score']:.3f} | "
              f"Support {int(d['support'])}")
    print("  Confusion Matrix  [row=True, col=Pred]:")
    for row in class_m["confusion_matrix"]:
        print(f"    {row}")

    print(f"\n  PRIORITY 2  |  Remaining Case Duration Estimation")
    if reg_name:
        print(f"  Model       :  {reg_name}")
    print(f"  R²          :  {reg_m['r2_score']:.4f}")
    print(f"  MAE         :  {reg_m['mae_days']:.1f} days  (~{reg_m['mae_months']} months)")
    print(f"  Median AE   :  {reg_m['median_ae_days']:.1f} days")
    print(f"  RMSE        :  {reg_m['rmse_days']:.1f} days")
    print(f"  Within 30d  :  {reg_m['within_30_days_pct']:.1f}%  of predictions within 1 month")
    print(f"  Within 60d  :  {reg_m['within_60_days_pct']:.1f}%  of predictions within 2 months")

    print(f"\n{sep}\n")
