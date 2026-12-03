"""Deterministic mapping from synthetic activity into raw CTR and fraud features.

Two adapter modes are supported, selected with the ADAI_FEATURE_ADAPTER
environment variable (read on every call, so it can be flipped without code
changes):

    v2      (default) Features line up with what the trained models actually saw:
            * CTR categoricals are mapped onto real Criteo tokens that exist in the
              model's frequency maps (see ``register_ctr_token_bank``). The legacy
              MD5 tokens never matched, so every categorical feature collapsed to 0
              and the model returned a near-constant ~0.2.
            * Outcome-bearing inputs are neutralised (event type, conversion flag,
              click-driven engagement score), so the model never sees the answer.
            * The fraud vector is complete (17 columns instead of 13), so
              ``app``/``device``/``os``/``channel`` no longer arrive as NaN.
    legacy  The original behaviour, kept for instant rollback.

Nothing here changes the *shape* of what callers receive: ``build_ctr_feature_dict``
still returns I1..I13 + C1..C26, and ``build_fraud_feature_dict`` still returns a flat
dict keyed by feature name.
"""

from __future__ import annotations

import hashlib
import heapq
import logging
import os
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

log = logging.getLogger(__name__)

CTR_NUM_COLS = [f"I{i}" for i in range(1, 14)]
CTR_CAT_COLS = [f"C{i}" for i in range(1, 27)]

ADAPTER_ENV_VAR = "ADAI_FEATURE_ADAPTER"
ADAPTER_V2 = "v2"
ADAPTER_LEGACY = "legacy"

# How many of the most frequent Criteo tokens per column a synthetic value may map to.
# Common tokens keep generated traffic looking like ordinary traffic rather than rare tail values.
CTR_TOKEN_BANK_SIZE = 64

# Columns that identify a single user/session. Mapping them to arbitrary tokens would only add
# random noise to the prediction, so they always resolve to the column's most common token.
_IDENTITY_CTR_COLUMNS = frozenset({"C1", "C14"})

# Pre-click engagement estimate per behaviour profile. The event generator's own
# engagement_score is higher for click/conversion events, which would leak the outcome.
_PROFILE_ENGAGEMENT = {
    "low_engagement": 0.18,
    "normal": 0.42,
    "highly_engaged": 0.7,
    "tech_focused": 0.62,
    "gaming_focused": 0.68,
    "sports_focused": 0.58,
    "shopping_focused": 0.52,
    "suspicious_high_frequency": 0.88,
}

_PROFILE_BASE_CTR = {
    "low_engagement": 0.015,
    "normal": 0.05,
    "highly_engaged": 0.18,
    "tech_focused": 0.12,
    "gaming_focused": 0.2,
    "sports_focused": 0.13,
    "shopping_focused": 0.1,
    "suspicious_high_frequency": 0.7,
}

# Readable names for SHAP output. The Criteo-trained model only knows I1..I13 / C1..C26, so the
# names follow what build_ctr_feature_dict puts in each column.
CTR_FEATURE_DISPLAY_NAMES: dict[str, str] = {
    "I1": "user age",
    "I2": "interaction count",
    "I3": "bid amount",
    "I4": "historical CTR",
    "I5": "hour of day",
    "I6": "minute of hour",
    "I7": "engagement score",
    "I8": "interest match",
    "I9": "day of week",
    "I10": "user id length",
    "I11": "ad id length",
    "I12": "campaign id",
    "I13": "session ad count",
    "C1": "user",
    "C2": "behaviour profile",
    "C3": "ad",
    "C4": "ad category",
    "C5": "brand",
    "C6": "device type",
    "C7": "operating system",
    "C8": "app",
    "C9": "channel",
    "C10": "location",
    "C11": "request type",
    "C12": "hour of day (category)",
    "C13": "day of week (category)",
    "C14": "session",
    "C15": "ad format",
    "C16": "interest match (category)",
    "C17": "premium user",
    "C18": "device affinity",
    "C19": "primary interest",
    "C20": "secondary interest",
    "C21": "campaign",
    "C22": "page category",
    "C23": "IP prefix",
    "C24": "ad keywords",
    "C25": "session recency",
    "C26": "ad status",
    "num_sum": "numeric activity total",
    "num_mean": "numeric activity mean",
    "num_nonzero": "numeric features present",
    "num_std": "numeric activity spread",
    "cat_sum": "category popularity total",
    "num_max": "numeric activity peak",
    "I1_x_I2": "age x interactions",
    "I3_x_I4": "bid x historical CTR",
}

# Inputs that are constant (or pure identifiers) for every synthetic event. They still feed the
# model, but would show up as a top SHAP driver in every explanation, so display code should skip
# them: I10/I11 are ID string lengths, I13 is a constant 0, C1/C14 are user/session identifiers,
# C11/C15/C17/C26 carry the same value on every event.
CTR_NON_INFORMATIVE_FEATURES = frozenset({"I10", "I11", "I13", "C1", "C11", "C14", "C15", "C17", "C26"})

# Token bank populated from the CTR model's frequency maps. Empty until registered.
_ctr_token_bank: dict[str, list[str]] = {}
_ctr_missing_token: dict[str, str] = {}


def get_adapter_mode() -> str:
    """Return the active adapter mode, defaulting to v2 for unknown values."""
    mode = os.getenv(ADAPTER_ENV_VAR, ADAPTER_V2).strip().lower()
    return ADAPTER_LEGACY if mode == ADAPTER_LEGACY else ADAPTER_V2


def display_feature_name(raw_name: str) -> str:
    """Translate a raw model feature name (e.g. ``C4``) into a readable one."""
    return CTR_FEATURE_DISPLAY_NAMES.get(str(raw_name), str(raw_name))


def register_ctr_token_bank(
    freq_maps: Mapping[str, Mapping[str, Any]],
    top_n: int = CTR_TOKEN_BANK_SIZE,
) -> None:
    """Build the per-column token bank from the CTR model's frequency maps.

    For every categorical column the ``top_n`` most frequent real tokens are kept (the
    ``MISSING`` placeholder is tracked separately). Synthetic values are then mapped onto
    these tokens deterministically, so the model's frequency lookup actually resolves.
    """
    bank: dict[str, list[str]] = {}
    missing: dict[str, str] = {}
    for column in CTR_CAT_COLS:
        mapping = freq_maps.get(column)
        if not mapping:
            continue
        has_missing = "MISSING" in mapping
        candidates = heapq.nlargest(
            top_n + (1 if has_missing else 0),
            ((token, count) for token, count in mapping.items() if token != "MISSING"),
            key=lambda item: item[1],
        )
        tokens = [token for token, _ in candidates][:top_n]
        if not tokens:
            continue
        bank[column] = tokens
        missing[column] = "MISSING" if has_missing else tokens[0]
    _ctr_token_bank.clear()
    _ctr_token_bank.update(bank)
    _ctr_missing_token.clear()
    _ctr_missing_token.update(missing)
    log.info("CTR token bank registered for %d/%d categorical columns", len(bank), len(CTR_CAT_COLS))


def clear_ctr_token_bank() -> None:
    """Remove the registered token bank (used by tests and for rollback)."""
    _ctr_token_bank.clear()
    _ctr_missing_token.clear()


def ctr_token_bank_ready() -> bool:
    """True once a token bank covering all CTR categorical columns is registered."""
    return all(column in _ctr_token_bank for column in CTR_CAT_COLS)


def _stable_token(value: Any, salt: str) -> str:
    raw = str(value or "missing").strip().lower()
    return hashlib.md5(f"{salt}:{raw}".encode("utf-8")).hexdigest()[:12]


def _stable_int(value: Any, salt: str, modulo: int) -> int:
    raw = str(value or "missing").strip().lower()
    digest = hashlib.md5(f"{salt}:{raw}".encode("utf-8")).hexdigest()
    return int(digest[:8], 16) % max(1, modulo)


def _ctr_token(column: str, value: Any, salt: str) -> str:
    """Resolve the token for one categorical column under the active adapter mode."""
    if get_adapter_mode() == ADAPTER_LEGACY or column not in _ctr_token_bank:
        return _stable_token(value, salt)
    tokens = _ctr_token_bank[column]
    if column in _IDENTITY_CTR_COLUMNS:
        return tokens[0]
    if value is None or str(value).strip() == "":
        return _ctr_missing_token.get(column, tokens[0])
    return tokens[_stable_int(value, f"{column}:{salt}", len(tokens))]


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _resolve_timestamp(raw: Any) -> datetime:
    if isinstance(raw, datetime):
        return raw
    if isinstance(raw, str):
        return datetime.fromisoformat(raw)
    return datetime.now(timezone.utc)


def build_ctr_feature_dict(event: Mapping[str, Any]) -> dict[str, Any]:
    """Build a CTR feature dict from event context without using the current outcome."""
    legacy = get_adapter_mode() == ADAPTER_LEGACY
    timestamp = _resolve_timestamp(event.get("timestamp"))

    user_id = str(event.get("user_id") or "user_unknown")
    ad_id = str(event.get("ad_id") or "ad_001")
    category = str(event.get("category") or "general")
    brand = str(event.get("brand") or "brand_unknown")
    device = str(event.get("device") or "desktop")
    os_name = str(event.get("os") or "windows")
    app = str(event.get("app") or "browser")
    channel = str(event.get("channel") or "search")
    profile = str(event.get("profile_name") or "normal")
    event_type = str(event.get("event_type") or "impression")
    location = str(event.get("location") or "unknown")
    session_id = str(event.get("session_id") or "session_unknown")
    ad_format = str(event.get("ad_format") or "banner")
    age = int(event.get("age") or 30)
    interaction_count = int(event.get("interaction_count") or 0)
    bid_amount = _as_float(event.get("bid_amount"), 1.5)

    profile_base_ctr = _PROFILE_BASE_CTR.get(profile.lower(), 0.05)
    historical_ctr = _as_float(event.get("historical_ctr"), profile_base_ctr)
    historical_ctr = max(0.0, min(0.95, historical_ctr))

    if legacy:
        engagement_score = _as_float(event.get("engagement_score"), 0.3)
        engagement_score = max(0.0, min(1.0, engagement_score))
        if engagement_score <= 0.0:
            engagement_score = _PROFILE_ENGAGEMENT.get(profile.lower(), 0.4)
    else:
        # The generator sets engagement higher on click/conversion events, so the event's own
        # value would reveal the outcome. Use the profile's pre-click estimate instead.
        engagement_score = _PROFILE_ENGAGEMENT.get(profile.lower(), 0.4)

    interest_match = _as_float(event.get("interest_match"), 0.0)
    if event.get("interest_match_flag") in (True, 1, "1", "true", "True"):
        interest_match = 1.0
    if interest_match <= 0.0 and event.get("interest_match_flag") is not None:
        interest_match = 1.0 if str(event.get("interest_match_flag")) not in {"0", "False", "false"} else 0.0
    interest_match = max(0.0, min(1.0, interest_match))

    hour = int(timestamp.hour)
    minute = int(timestamp.minute)
    weekday = int(timestamp.weekday())
    matched_interest = 1 if str(event.get("interest_match_flag") or "0") not in {"0", "False", "false"} else 0

    if legacy:
        session_ad_signal = float(1 if event_type == "conversion" else 0)
        request_type = event_type
    else:
        # Conversion flag and event type are outcomes, not context available at decision time.
        session_ad_signal = float(max(0, int(_as_float(event.get("session_ad_count"), 0.0))))
        request_type = "ad_request"

    num_values = {
        "I1": float(age),
        "I2": float(max(0, interaction_count)),
        "I3": float(bid_amount),
        "I4": float(max(0.0, min(1.0, historical_ctr))),
        "I5": float(hour),
        "I6": float(minute),
        "I7": float(max(0.0, min(1.0, engagement_score))),
        "I8": float(max(0.0, min(1.0, interest_match))),
        "I9": float(weekday),
        "I10": float(len(str(user_id))),
        "I11": float(len(str(ad_id))),
        "I12": float(event.get("campaign_id") or 1),
        "I13": session_ad_signal,
    }

    cat_values = {
        "C1": _ctr_token("C1", user_id, "user"),
        "C2": _ctr_token("C2", profile, "profile"),
        "C3": _ctr_token("C3", ad_id, "ad"),
        "C4": _ctr_token("C4", category, "category"),
        "C5": _ctr_token("C5", brand, "brand"),
        "C6": _ctr_token("C6", device, "device"),
        "C7": _ctr_token("C7", os_name, "os"),
        "C8": _ctr_token("C8", app, "app"),
        "C9": _ctr_token("C9", channel, "channel"),
        "C10": _ctr_token("C10", location, "location"),
        "C11": _ctr_token("C11", request_type, "event"),
        "C12": _ctr_token("C12", str(hour), "hour"),
        "C13": _ctr_token("C13", str(weekday), "weekday"),
        "C14": _ctr_token("C14", session_id, "session"),
        "C15": _ctr_token("C15", ad_format, "format"),
        "C16": _ctr_token("C16", str(matched_interest), "interest_match"),
        "C17": _ctr_token("C17", str(event.get("is_premium") or 0), "premium"),
        "C18": _ctr_token("C18", str(event.get("device_affinity") or "general"), "device_affinity"),
        "C19": _ctr_token("C19", str(event.get("primary_interest") or "general"), "interest"),
        "C20": _ctr_token("C20", str(event.get("secondary_interest") or "general"), "secondary_interest"),
        "C21": _ctr_token("C21", str(event.get("campaign_name") or "campaign"), "campaign"),
        "C22": _ctr_token("C22", str(event.get("page_category") or "home"), "page_category"),
        "C23": _ctr_token("C23", str(event.get("user_ip_prefix") or "0.0.0"), "ip_prefix"),
        "C24": _ctr_token("C24", str(event.get("ad_keyword_hash") or "keyword"), "keyword"),
        "C25": _ctr_token("C25", str(event.get("historical_session_bucket") or "recent"), "session_bucket"),
        "C26": _ctr_token("C26", str(event.get("ad_status") or "active"), "status"),
    }

    return {**num_values, **cat_values}


# app_count / channel_count were dataset-wide totals in training (fitted scaler means below). The
# runner's counters are per-window and orders of magnitude smaller, which the XGBoost model reads
# as fraud (about half of benign traffic was flagged in testing). In v2 these two counts are
# therefore expressed relative to the window average and anchored at the training mean, so typical
# traffic looks typical regardless of throughput. Per-IP counts already share the training scale.
FRAUD_TRAIN_MEAN_APP_COUNT = 9376.3
FRAUD_TRAIN_MEAN_CHANNEL_COUNT = 2441.2


def _scaled_total_count(counts: Any, lookup_key: str, train_mean: float) -> float:
    """Express one windowed total relative to the window average, on the training scale."""
    if not isinstance(counts, Mapping) or not counts:
        return float(train_mean)
    values = [float(v) for v in counts.values() if isinstance(v, (int, float)) and v > 0]
    if not values:
        return float(train_mean)
    window_mean = sum(values) / len(values)
    current = max(1.0, float(counts.get(lookup_key, 0) or 0))
    return float(train_mean * current / max(window_mean, 1.0))


# The fraud model was trained on integer-coded app/device/os/channel columns. Codes below are
# chosen to sit inside that training range (derived from the fitted scaler: app mean ~12,
# channel mean ~269, os mean ~23, device dominated by a few small codes). They are demo-level
# stand-ins for the synthetic names, not a semantic encoding.
_FRAUD_DEVICE_CODES = {"mobile": 1, "desktop": 2, "tablet": 0}
_FRAUD_OS_CODES = (13, 17, 18, 19, 22)


def _fraud_identity_codes(app_name: str, device_name: str, os_name: str, channel_name: str) -> dict[str, int]:
    return {
        "app": 1 + _stable_int(app_name, "fraud_app", 24),
        "device": _FRAUD_DEVICE_CODES.get(device_name.strip().lower(), 1),
        "os": _FRAUD_OS_CODES[_stable_int(os_name, "fraud_os", len(_FRAUD_OS_CODES))],
        "channel": 100 + _stable_int(channel_name, "fraud_channel", 381),
    }


def build_fraud_feature_dict(event: Mapping[str, Any], history: Mapping[str, Any]) -> dict[str, float | int]:
    """Build the fraud feature vector expected by the trained fraud pipeline."""
    timestamp = _resolve_timestamp(event.get("timestamp"))

    ip_address = str(event.get("ip") or "0.0.0.0")
    app_name = str(event.get("app") or "browser")
    channel_name = str(event.get("channel") or "search")
    device_name = str(event.get("device") or "desktop")
    os_name = str(event.get("os") or "windows")

    hour = int(timestamp.hour)
    minute = int(timestamp.minute)
    day = int(timestamp.day)
    day_of_week = int(timestamp.weekday())
    is_night = int(hour <= 5)
    is_peak_hour = int(9 <= hour <= 21)

    def hist_value(key: str, lookup_key: str, default: int = 0) -> int:
        value = history.get(key, {})
        if isinstance(value, Mapping):
            return int(value.get(lookup_key, default) or default)
        return int(value or default)

    features: dict[str, float | int] = {
        "hour": hour,
        "day": day,
        "day_of_week": day_of_week,
        "minute": minute,
        "is_night": is_night,
        "is_peak_hour": is_peak_hour,
        "ip_click_count": hist_value("ip_click_count", ip_address, 0),
        "ip_app_count": hist_value("ip_app_count", f"{ip_address}:{app_name}", 0),
        "ip_os_count": hist_value("ip_os_count", f"{ip_address}:{os_name}", 0),
        "ip_device_count": hist_value("ip_device_count", f"{ip_address}:{device_name}", 0),
        "ip_hour_count": hist_value("ip_hour_count", f"{ip_address}:{hour}", 0),
        "channel_count": hist_value("channel_count", channel_name, 0),
        "app_count": hist_value("app_count", app_name, 0),
    }

    if get_adapter_mode() != ADAPTER_LEGACY:
        features["channel_count"] = _scaled_total_count(
            history.get("channel_count"), channel_name, FRAUD_TRAIN_MEAN_CHANNEL_COUNT
        )
        features["app_count"] = _scaled_total_count(
            history.get("app_count"), app_name, FRAUD_TRAIN_MEAN_APP_COUNT
        )
        features.update(_fraud_identity_codes(app_name, device_name, os_name, channel_name))

    return features