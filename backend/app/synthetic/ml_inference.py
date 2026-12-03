"""Concrete runtime inference adapters for the real CTR, fraud, and recommender models."""

from __future__ import annotations

import hashlib
import logging
import math
import os
import re
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import pandas as pd

from app.synthetic.feature_builder import (
    CTR_NON_INFORMATIVE_FEATURES,
    build_ctr_feature_dict,
    build_fraud_feature_dict,
    display_feature_name,
    register_ctr_token_bank,
)

log = logging.getLogger(__name__)

# ── Fraud ensemble configuration ─────────────────────────────────────────────
# Final fraud score = IF_WEIGHT * isolation_probability + XGB_WEIGHT * xgb_probability
IF_WEIGHT: float = 0.3
XGB_WEIGHT: float = 0.7
FRAUD_THRESHOLD: float = 0.50

# Steepness of the logistic that converts the Isolation Forest decision value
# into a 0-1 probability. decision_function() is 0 at the model's own outlier
# boundary (negative = outlier, positive = inlier) and typically spans about
# +/-0.15, so 15.0 maps -0.1 -> ~0.82 and +0.1 -> ~0.18. Tune here if needed.
IF_SIGMOID_STEEPNESS: float = 15.0


def isolation_probability(decision_value: float, steepness: float = IF_SIGMOID_STEEPNESS) -> float:
    """Map one Isolation Forest decision_function value to an outlier probability.

    The mapping is a fixed logistic centred on the model's own decision boundary
    (decision == 0 -> 0.5). It deliberately uses no batch statistics: the old
    min/max normalisation was computed over the single row being scored, so it
    always collapsed to 1.0 and added a constant 0.3 to every fraud score.
    """
    exponent = max(-50.0, min(50.0, steepness * float(decision_value)))
    return 1.0 / (1.0 + math.exp(exponent))


# ── Fraud rule layer (PRD Module 3: hard blocks for impossible behaviour) ─────
# Thresholds were checked against the generator's behaviour profiles in a 5-minute simulation:
# 4 clicks in one session within 10 s flagged 93% of bot sessions and 0.15% of normal sessions
# (3 clicks flagged 1.7% of normal sessions, so it is too aggressive). Per-IP velocity cannot
# separate the generator's bots (they rotate across 12 IPs), so that rule only guards floods.
RULE_SESSION_BURST_CLICKS: int = 4
RULE_SESSION_BURST_SCORE: float = 0.90
RULE_IP_VELOCITY_CLICKS: int = 100
RULE_IP_VELOCITY_SCORE: float = 0.99
# When the Isolation Forest itself says "outlier" (probability >= this), its probability becomes a
# floor for the final score, so an anomaly the weighted ensemble would dilute is still reported.
IF_OVERRIDE_THRESHOLD: float = 0.50

FRAUD_RULES_ENV_VAR = "ADAI_FRAUD_RULES"


def fraud_rules_enabled() -> bool:
    """Rule layer and Isolation Forest override are on unless ADAI_FRAUD_RULES=off."""
    return os.getenv(FRAUD_RULES_ENV_VAR, "on").strip().lower() != "off"


def evaluate_fraud_rules(velocity: Any) -> tuple[float, list[str]]:
    """Score click-velocity signals produced by ``ActivityWindow``; returns (score, rules hit)."""
    if not isinstance(velocity, Mapping):
        return 0.0, []
    hits: list[str] = []
    score = 0.0
    if int(velocity.get("ip_clicks_window") or 0) > RULE_IP_VELOCITY_CLICKS:
        hits.append("ip_click_velocity")
        score = max(score, RULE_IP_VELOCITY_SCORE)
    if int(velocity.get("session_clicks_window") or 0) >= RULE_SESSION_BURST_CLICKS:
        hits.append("session_click_burst")
        score = max(score, RULE_SESSION_BURST_SCORE)
    return score, hits


# ── CTR probability calibration ──────────────────────────────────────────────
# The CTR model was trained with scale_pos_weight=3.0, which inflates its probabilities (typical
# synthetic traffic scored about 0.55). Dividing the weighted odds by the weight recovers the
# unweighted probability: p / (p + w * (1 - p)).
CTR_CALIBRATION_ENV_VAR = "ADAI_CTR_CALIBRATION"
CTR_TRAIN_SCALE_POS_WEIGHT: float = 3.0
# Same bands the predictor uses for click_label / ad_decision, re-applied to calibrated values.
CTR_LABEL_BANDS = ((0.60, "HIGH", "SERVE"), (0.35, "MEDIUM", "SERVE"), (0.20, "LOW", "REVIEW"))


def ctr_calibration_enabled() -> bool:
    """Calibration is on unless ADAI_CTR_CALIBRATION=off."""
    return os.getenv(CTR_CALIBRATION_ENV_VAR, "on").strip().lower() != "off"


def calibrate_click_probability(probability: float, weight: float = CTR_TRAIN_SCALE_POS_WEIGHT) -> float:
    """Undo the training-time positive-class weighting on one probability."""
    p = min(max(float(probability), 0.0), 1.0)
    denominator = p + weight * (1.0 - p)
    return p / denominator if denominator > 0 else 0.0


def ctr_label_and_decision(probability: float) -> tuple[str, str]:
    for threshold, label, decision in CTR_LABEL_BANDS:
        if probability >= threshold:
            return label, decision
    return "VERY_LOW", "SKIP"


# ── Recommendation user mapping ──────────────────────────────────────────────
# The recommender was trained on profiles usr_001..usr_500; database users are user_0001... so
# no database user matched and the collaborative score (35% of the hybrid) was always 0.
REC_USER_MAPPING_ENV_VAR = "ADAI_REC_USER_MAPPING"


def rec_user_mapping_enabled() -> bool:
    """Interest-matched profile mapping is on unless ADAI_REC_USER_MAPPING=off."""
    return os.getenv(REC_USER_MAPPING_ENV_VAR, "on").strip().lower() != "off"


def primary_interest_token(interests: Any) -> str:
    """First interest in a free-text interests string, lower-cased ('Gaming, tech' -> 'gaming')."""
    parts = re.split(r"[,;|/]", str(interests or ""))
    return parts[0].strip().lower() if parts else ""


class SyntheticInferenceError(RuntimeError):
    """Raised when a model cannot be loaded or called."""


def _backend_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _ml_root() -> Path:
    return _backend_root() / "ml"


def _candidate_model_dirs() -> list[Path]:
    root = _ml_root()
    return [root / "save_model", root / "save_models", root / "saved_models"]


class CTRInferenceAdapter:
    def __init__(self) -> None:
        self.predictor = None
        self._load()

    def _load(self) -> None:
        try:
            import ml.inference_pipeline as inference_pipeline

            artifacts_dir = next((p for p in _candidate_model_dirs() if p.exists()), None)
            if artifacts_dir is None:
                raise FileNotFoundError(f"CTR artifacts directory not found in {_candidate_model_dirs()}")
            inference_pipeline.ARTIFACTS_DIR = str(artifacts_dir)
            self.predictor = inference_pipeline.CTRPredictor(model_type="xgboost")
            # Let the feature builder map synthetic categories onto tokens the model has seen,
            # and keep constant/identifier columns out of SHAP explanations.
            freq_maps = getattr(self.predictor, "freq_maps", None)
            if freq_maps:
                register_ctr_token_bank(freq_maps)
            self.predictor.shap_exclude = CTR_NON_INFORMATIVE_FEATURES
            log.info("CTR model loaded from %s", artifacts_dir)
        except Exception as exc:  # pragma: no cover - model may be missing in local run
            log.error("[CTR ERROR] Failed to load real CTR predictor: %s", exc)
            self.predictor = None

    def predict(self, event: dict[str, Any]) -> dict[str, Any] | None:
        if self.predictor is None:
            log.error("[CTR ERROR] Real CTR predictor unavailable for event %s", event.get('user_id'))
            return None
        try:
            start = time.perf_counter()
            ctr_input = build_ctr_feature_dict(event)
            ctr_fields = {key: ctr_input.get(key) for key in [f"I{i}" for i in range(1, 14)] + [f"C{i}" for i in range(1, 27)]}
            log.info("[CTR RAW] user=%s ad=%s field_values=%s", event.get('user_id'), event.get('ad_id'), ctr_fields)
            result = self.predictor.predict(ctr_input, include_shap=True)
            self._postprocess(result)
            latency_ms = (time.perf_counter() - start) * 1000
            result["inference_latency_ms"] = round(latency_ms, 2)
            result["prd_latency_ok"] = latency_ms < 30.0
            log.info(
                "[CTR] probability=%s label=%s decision=%s latency=%.2fms",
                result.get("click_probability"),
                result.get("click_label"),
                result.get("ad_decision"),
                result.get("inference_latency_ms"),
            )
            return result
        except Exception as exc:
            log.error("[CTR ERROR] Real CTR inference failed for user=%s ad=%s: %s", event.get('user_id'), event.get('ad_id'), exc)
            return None


    @staticmethod
    def _postprocess(result: dict[str, Any]) -> None:
        """Calibrate the probability and give SHAP features readable names, in place."""
        raw_probability = result.get("click_probability")
        if raw_probability is not None and ctr_calibration_enabled():
            calibrated = round(calibrate_click_probability(raw_probability), 4)
            result["raw_click_probability"] = raw_probability
            result["click_probability"] = calibrated
            if "click_label" in result:
                label, decision = ctr_label_and_decision(calibrated)
                result["click_label"] = label
                result["ad_decision"] = decision

        explanation = result.get("shap_explanation")
        if explanation:
            readable = []
            for item in explanation:
                entry = dict(item)
                raw_name = item.get("feature")
                name = display_feature_name(raw_name)
                entry["raw_feature"] = raw_name
                entry["feature"] = name
                if item.get("direction") is not None and item.get("shap_value") is not None:
                    entry["plain_english"] = (
                        f"'{name}' {item['direction']} click probability by {abs(float(item['shap_value'])):.3f}"
                    )
                readable.append(entry)
            result["shap_explanation"] = readable


class FraudPredictor:
    def __init__(self) -> None:
        self.model = None
        self.isolation_forest = None
        self.scaler = None
        self.feature_columns = None
        self._load()

    def _load(self) -> None:
        try:
            saved_dir = next((p for p in _candidate_model_dirs() if p.exists() and (p / "fraud_xgboost.pkl").exists()), None)
            if saved_dir is None:
                saved_dir = next((p for p in _candidate_model_dirs() if p.exists()), None)
            if saved_dir is None:
                raise FileNotFoundError(f"Fraud artifacts directory not found in {_candidate_model_dirs()}")
            self.model = joblib.load(saved_dir / "fraud_xgboost.pkl")
            self.isolation_forest = joblib.load(saved_dir / "isolation_forest.pkl")
            self.scaler = joblib.load(saved_dir / "fraud_scaler.pkl")
            self.feature_columns = joblib.load(saved_dir / "fraud_feature_columns.pkl")
            log.info("Fraud model artifacts loaded from %s", saved_dir)
        except Exception as exc:
            log.error("[FRAUD ERROR] Failed to load real fraud pipeline: %s", exc)
            self.model = None
            self.isolation_forest = None
            self.scaler = None
            self.feature_columns = None

    def predict(self, event: dict[str, Any], history: dict[str, Any]) -> dict[str, Any] | None:
        if (
            self.model is None
            or self.isolation_forest is None
            or self.scaler is None
            or self.feature_columns is None
        ):
            log.error("[FRAUD ERROR] Real fraud model unavailable for user=%s", event.get('user_id'))
            return None
        try:
            start = time.perf_counter()
            features = build_fraud_feature_dict(event, history)
            frame = pd.DataFrame([features], columns=self.feature_columns)
            scaled = self.scaler.transform(frame)
            xgb_prob = float(self.model.predict_proba(scaled)[0][1])
            decision_value = float(self.isolation_forest.decision_function(scaled)[0])
            isolation_prob = isolation_probability(decision_value)
            ensemble_score = IF_WEIGHT * isolation_prob + XGB_WEIGHT * xgb_prob
            rule_score, rule_hits = (0.0, [])
            isolation_override = 0.0
            if fraud_rules_enabled():
                rule_score, rule_hits = evaluate_fraud_rules(history.get("velocity"))
                if isolation_prob >= IF_OVERRIDE_THRESHOLD:
                    isolation_override = isolation_prob
            fraud_score = float(max(0.0, min(1.0, max(ensemble_score, rule_score, isolation_override))))
            label = "FRAUD" if fraud_score >= FRAUD_THRESHOLD else "CLEAN"
            if rule_hits or isolation_override > 0.0:
                category = "Bot"
            else:
                category = "Suspicious" if label == "FRAUD" else "Clean"
            latency_ms = (time.perf_counter() - start) * 1000
            result = {
                "fraud_score": round(fraud_score, 4),
                "fraud_label": label,
                "fraud_category": category,
                "model": "xgboost+isolation_forest",
                "xgboost_probability": round(xgb_prob, 4),
                "isolation_probability": round(isolation_prob, 4),
                "isolation_decision_value": round(decision_value, 4),
                "score_components": {
                    "ensemble": round(ensemble_score, 4),
                    "rule": round(rule_score, 4),
                    "isolation_override": round(isolation_override, 4),
                },
                "rule_hits": rule_hits,
                "inference_latency_ms": round(latency_ms, 2),
                "raw_features": features,
            }
            log.info("[FRAUD RAW] user=%s ip=%s features=%s", event.get('user_id'), event.get('ip'), features)
            log.info(
                "[FRAUD] score=%.4f label=%s xgb=%.4f iso=%.4f rules=%s latency=%.2fms",
                fraud_score, label, xgb_prob, isolation_prob, rule_hits or "-", latency_ms,
            )
            return result
        except Exception as exc:
            log.error("[FRAUD ERROR] Real fraud inference failed for user=%s ip=%s: %s", event.get('user_id'), event.get('ip'), exc)
            return None


class RecommendationEngine:
    def __init__(self) -> None:
        self.tf_idf = None
        self.ad_matrix = None
        self.svd_model = None
        self.user_encoder = None
        self.ad_encoder = None
        self.predicted_matrix = None
        self.interest_keywords = None
        self.weights = None
        self.ads = None
        self.users = None
        self._load()

    def _load(self) -> None:
        try:
            saved_dir = next((p for p in _candidate_model_dirs() if p.exists() and (p / "tfidf_vectorizer.pkl").exists()), None)
            if saved_dir is None:
                saved_dir = next((p for p in _candidate_model_dirs() if p.exists()), None)
            if saved_dir is None:
                raise FileNotFoundError(f"Recommendation artifacts directory not found in {_candidate_model_dirs()}")
            data_dir = _ml_root() / "data" / "synthetic"
            self.tf_idf = joblib.load(saved_dir / "tfidf_vectorizer.pkl")
            self.ad_matrix = joblib.load(saved_dir / "ad_tfidf_matrix.pkl")
            self.svd_model = joblib.load(saved_dir / "svd_model.pkl")
            self.user_encoder = joblib.load(saved_dir / "user_encoder.pkl")
            self.ad_encoder = joblib.load(saved_dir / "ad_encoder.pkl")
            self.predicted_matrix = joblib.load(saved_dir / "predicted_score_matrix.pkl")
            self.interest_keywords = joblib.load(saved_dir / "interest_keywords_map.pkl")
            self.weights = joblib.load(saved_dir / "hybrid_weights.pkl")
            self.ads = pd.read_csv(data_dir / "ad_catalogue.csv")
            self.users = pd.read_csv(data_dir / "user_profiles.csv")
            self._build_profile_pools()
            log.info("Recommendation artifacts loaded from %s", saved_dir)
        except Exception as exc:
            log.error("[RECOMMENDATION ERROR] Failed to load real recommendation engine: %s", exc)
            self.tf_idf = None
            self.ad_matrix = None
            self.svd_model = None
            self.user_encoder = None
            self.ad_encoder = None
            self.predicted_matrix = None
            self.interest_keywords = None
            self.weights = None
            self.ads = None
            self.users = None

    _profile_pools: dict[str, list[pd.Series]] = {}

    def _build_profile_pools(self) -> None:
        """Group training profiles by primary interest, keeping only ones the collaborative model knows."""
        known = set(self.user_encoder.classes_) if self.user_encoder is not None else None
        pools: dict[str, list[pd.Series]] = {}
        for _, row in self.users.iterrows():
            if known is not None and str(row["user_id"]) not in known:
                continue
            pools.setdefault(str(row["primary_interest"]).strip().lower(), []).append(row)
        self._profile_pools = pools

    def _resolve_profile(self, user_id: str, interests: str) -> pd.Series | None:
        """Training profile to score ``user_id`` with, or None to use the interests text directly.

        Exact matches (usr_### ids) are used as-is. Database users (user_####) have no training
        profile, so each is mapped, deterministically from its id, onto a training profile with
        the same primary interest. That gives a real collaborative score that agrees with the
        interest shown in the explanation.
        """
        exact = self.users[self.users["user_id"] == user_id]
        if not exact.empty:
            return exact.iloc[0]
        if not rec_user_mapping_enabled():
            return None
        pool = self._profile_pools.get(primary_interest_token(interests))
        if not pool:
            return None
        digest = hashlib.md5(str(user_id).encode("utf-8")).hexdigest()
        return pool[int(digest[:8], 16) % len(pool)]

    def _get_content_scores(self, user_row: pd.Series) -> np.ndarray:
        primary = str(user_row.get("primary_interest", "tech"))
        secondary = str(user_row.get("secondary_interest", "lifestyle"))
        primary_text = self.interest_keywords.get(primary, primary)
        secondary_text = self.interest_keywords.get(secondary, secondary)
        user_text = f"{primary_text} {primary_text} {secondary_text}"
        user_vector = self.tf_idf.transform([user_text])
        return (user_vector @ self.ad_matrix.T).toarray().flatten()

    def _get_collab_scores(self, user_id: str) -> np.ndarray:
        scores = np.zeros(len(self.ads), dtype=float)
        if self.user_encoder is None or self.ad_encoder is None:
            return scores
        if user_id not in self.user_encoder.classes_:
            return scores
        user_idx = int(self.user_encoder.transform([user_id])[0])
        for i, ad_id in enumerate(self.ads["ad_id"].tolist()):
            if str(ad_id) in self.ad_encoder.classes_:
                ad_idx = int(self.ad_encoder.transform([str(ad_id)])[0])
                scores[i] = float(self.predicted_matrix[user_idx, ad_idx])
        max_score = float(np.max(scores)) if scores.size else 0.0
        min_score = float(np.min(scores)) if scores.size else 0.0
        if max_score > 0.0:
            score_span = max_score - min_score
            if score_span > 0.0:
                scores = (scores - min_score) / score_span
        return scores

    def recommend(self, user_id: str, age: int, interests: str, seen_ad_ids: list[str] | None = None) -> dict[str, Any] | None:
        if self.tf_idf is None or self.ad_matrix is None or self.users is None or self.ads is None:
            log.error("[RECOMMENDATION ERROR] Real recommendation engine unavailable for user=%s", user_id)
            return None
        try:
            seen = {str(ad_id) for ad_id in (seen_ad_ids or [])}
            active_ads = self.ads[self.ads["is_active"] == 1].copy().reset_index(drop=True)
            profile_row = self._resolve_profile(user_id, interests)
            if profile_row is None:
                user_row = pd.Series({"user_id": user_id, "age": age, "primary_interest": interests or "tech", "secondary_interest": "lifestyle"})
            else:
                user_row = profile_row
            mapped_profile_id = str(user_row.get("user_id", user_id))
            content_scores = self._get_content_scores(user_row)
            collab_scores = self._get_collab_scores(mapped_profile_id)
            bid_values = active_ads["bid_amount"].astype(float).to_numpy(dtype=float)
            bid_min = float(np.min(bid_values)) if bid_values.size else 0.0
            bid_max = float(np.max(bid_values)) if bid_values.size else 0.0
            bid_norm = (bid_values - bid_min) / (bid_max - bid_min) if bid_values.size and bid_max > bid_min else np.zeros_like(bid_values, dtype=float)
            final_scores = np.zeros(len(active_ads), dtype=float)
            for index, row in active_ads.iterrows():
                ad_id = str(row["ad_id"])
                if ad_id in seen:
                    continue
                age_min = int(row["target_age_min"])
                age_max = int(row["target_age_max"])
                if age < age_min or age > age_max:
                    continue
                ad_position = int(self.ads.index[self.ads["ad_id"].astype(str) == ad_id][0]) if ad_id in self.ads["ad_id"].astype(str).tolist() else index
                content_score = float(content_scores[ad_position]) if ad_position < len(content_scores) else 0.0
                collab_score = float(collab_scores[ad_position]) if ad_position < len(collab_scores) else 0.0
                final_score = float(self.weights["content"] * content_score + self.weights["collab"] * collab_score + self.weights["bid"] * float(bid_norm[index]))
                final_scores[index] = final_score

            candidates = []
            for index, row in active_ads.iterrows():
                ad_id = str(row["ad_id"])
                if ad_id in seen:
                    continue
                age_min = int(row["target_age_min"])
                age_max = int(row["target_age_max"])
                if age < age_min or age > age_max:
                    continue
                ad_position = int(self.ads.index[self.ads["ad_id"].astype(str) == ad_id][0]) if ad_id in self.ads["ad_id"].astype(str).tolist() else index
                final_score = float(final_scores[index])
                if final_score <= 0.0:
                    continue
                candidates.append({
                    "ad_id": ad_id,
                    "ad_name": str(row["ad_name"]),
                    "category": str(row["category"]),
                    "brand": str(row["brand_name"]),
                    "final_score": round(final_score, 4),
                    "content_score": round(float(content_scores[ad_position]) if ad_position < len(content_scores) else 0.0, 4),
                    "collab_score": round(float(collab_scores[ad_position]) if ad_position < len(collab_scores) else 0.0, 4),
                    "bid_score": round(float(bid_norm[index]), 4),
                    "explanation": f"Recommended because it matches your interest in {user_row.get('primary_interest', interests)}",
                })
            candidates.sort(key=lambda item: item["final_score"], reverse=True)
            top = candidates[:5]
            selected = top[0] if top else None
            if not selected:
                return None
            log.info("[RECOMMENDER] user=%s top_ad=%s score=%.4f", user_id, selected["ad_id"], selected["final_score"])
            return {
                "user_id": user_id,
                "recommendation_score": float(selected["final_score"]),
                "ad_id": selected["ad_id"],
                "ad_name": selected["ad_name"],
                "category": selected["category"],
                "brand": selected["brand"],
                "explanation": selected["explanation"],
                "mapped_profile_id": mapped_profile_id,
                "candidates": top,
                "inference_latency_ms": 0.0,
            }
        except Exception as exc:
            log.error("[RECOMMENDATION ERROR] Real recommender failed for user=%s: %s", user_id, exc)
            return None


def build_enriched_event(event: dict[str, Any], history: dict[str, Any], run_ctr: bool = True, run_fraud: bool = True, run_recommendation: bool = True) -> dict[str, Any]:
    """Run the actual ML pipelines for the synthetic event and return their outputs."""
    result = dict(event)
    ctr_adapter = CTRInferenceAdapter() if run_ctr else None
    fraud_predictor = FraudPredictor() if run_fraud else None
    recommendation_engine = RecommendationEngine() if run_recommendation else None

    if ctr_adapter is not None:
        result["ctr_result"] = ctr_adapter.predict(result)
    if fraud_predictor is not None:
        result["fraud_result"] = fraud_predictor.predict(result, history)
    if recommendation_engine is not None:
        seen_ads = history.get("seen_ad_ids", [])
        result["recommendation_result"] = recommendation_engine.recommend(
            user_id=str(result.get("user_id") or "unknown"),
            age=int(result.get("age") or 25),
            interests=str(result.get("interests") or "tech"),
            seen_ad_ids=list(seen_ads),
        )
    return result