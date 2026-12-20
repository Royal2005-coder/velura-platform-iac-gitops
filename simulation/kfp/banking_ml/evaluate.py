"""Thresholds on validation, test metrics and the promotion rule (same contract as upstream fraud_ml.evaluate).

thresholds  t_low = score above which 1% of legitimate payments fall (step-up),
            t_high = the 0.1% point (decline), chosen on validation labels
metrics     on test: PR-AUC, ROC-AUC, recall at 1% FPR, precision / recall of a decline,
            share of payments declined and stepped up
promotion   passed = no production model yet, or PR-AUC gain >= min_pr_auc_gain and
            recall@1%FPR not worse
"""
from dataclasses import dataclass

import numpy as np
from sklearn.metrics import average_precision_score, roc_auc_score

DECLINE_FPR, STEP_UP_FPR = 0.001, 0.01


def threshold_at_fpr(y, score, fpr):
    """Smallest score that flags at most `fpr` of the negatives."""
    return float(np.quantile(score[y == 0], 1 - fpr))


def recall_at_fpr(y, score, fpr):
    """Share of frauds caught when `fpr` of legitimate payments may be flagged."""
    return float((score[y == 1] > threshold_at_fpr(y, score, fpr)).mean())


@dataclass
class ModelEvaluator:
    min_pr_auc_gain: float = 0.005

    @staticmethod
    def thresholds(y_val, s_val):
        return {
            "t_low": threshold_at_fpr(y_val, s_val, STEP_UP_FPR),
            "t_high": threshold_at_fpr(y_val, s_val, DECLINE_FPR),
        }

    @staticmethod
    def metrics(y, s, t):
        decline = s >= t["t_high"]
        step_up = (s >= t["t_low"]) & (s < t["t_high"])
        tp = int((decline & (y == 1)).sum())
        return {
            "pr_auc": float(average_precision_score(y, s)),
            "roc_auc": float(roc_auc_score(y, s)),
            "recall_at_1pct_fpr": recall_at_fpr(y, s, 0.01),
            "precision_at_t_high": tp / max(int(decline.sum()), 1),
            "recall_at_t_high": tp / max(int(y.sum()), 1),
            "decline_rate": float(decline.mean()),
            "step_up_rate": float(step_up.mean()),
            "test_rows": float(len(y)),
            "test_fraud_rate": float(y.mean()),
        }

    def passed(self, new, production):
        if production is None:
            return True
        return (
            new["pr_auc"] - production["pr_auc"] >= self.min_pr_auc_gain
            and new["recall_at_1pct_fpr"] >= production["recall_at_1pct_fpr"]
        )
