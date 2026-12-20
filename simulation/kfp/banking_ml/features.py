"""Feature contract `velura_bank_fraud_v1`: 20 features built point-in-time from the gold layer.

Sources (gold snapshot exported from the batch medallion job):
  label_transaction            labels (is_fraud as of label_as_of, event_timestamp)
  fact_transaction             channel / auth_method / currency / merchant / unit / txn_ts
  feat_card_txn_stats_daily    daily card aggregates, joined as-of event_timestamp (stats_ts <= t)
  dim_card                     issue_ts
  dim_merchant                 is_online

Point-in-time rules:
  * a row is usable only when its authorization is mature: event_timestamp < label_as_of - 60d
  * daily aggregates use the latest stats row with stats_ts <= event_timestamp (no future leak)
  * rolling 10m / 1h windows count only authorizations at or before the current transaction
"""
import numpy as np
import pandas as pd

FEATURES = [
    # 7 daily card aggregates (feat_card_txn_stats_daily, as-of event_timestamp)
    "txn_count_30d",
    "distinct_merchants_30d",
    "avg_amount_90d",
    "std_amount_90d",
    "ecom_ratio_90d",
    "foreign_txn_ratio_90d",
    "dispute_count_180d",
    # 4 realtime rolling windows (fact_transaction, per card, at or before t)
    "auth_count_10m_now",
    "amount_sum_1h_now",
    "distinct_merchants_1h_now",
    "distinct_units_1h_now",
    # 9 derived / categorical
    "days_since_last_active",
    "amount",
    "amount_to_avg_ratio",
    "days_since_card_issue",
    "is_ecom",
    "is_foreign",
    "is_night",
    "is_otp",
    "merchant_is_online",
]

# Features that may be NULL before a card's first active day (same allowance as upstream validation).
HISTORY_FEATURES = [
    "txn_count_30d",
    "distinct_merchants_30d",
    "avg_amount_90d",
    "std_amount_90d",
    "ecom_ratio_90d",
    "foreign_txn_ratio_90d",
    "dispute_count_180d",
    "days_since_last_active",
    "amount_to_avg_ratio",
]

STATS_FEATURES = [
    "txn_count_30d",
    "distinct_merchants_30d",
    "avg_amount_90d",
    "std_amount_90d",
    "ecom_ratio_90d",
    "foreign_txn_ratio_90d",
    "dispute_count_180d",
]

MATURITY_DAYS = 60


def mature_cutoff(label_as_of):
    """Authorizations at or after this instant still have immature labels."""
    return pd.Timestamp(label_as_of) - pd.Timedelta(days=MATURITY_DAYS)


def _rolling_windows(fact):
    """Per-card rolling 10m / 1h aggregates and time since the previous authorization."""
    f = (
        fact[["transaction_id", "card_id", "txn_ts", "merchant_id", "txn_unit", "amount_vnd"]]
        .dropna(subset=["card_id", "txn_ts"])
        .sort_values(["card_id", "txn_ts", "transaction_id"])
        .reset_index(drop=True)
    )
    n = len(f)
    ts = pd.to_datetime(f["txn_ts"]).to_numpy(dtype="datetime64[ns]").astype("int64")
    amt = f["amount_vnd"].to_numpy(dtype="float64")
    mer = f["merchant_id"].astype(str).to_numpy()
    unit = f["txn_unit"].astype(str).to_numpy()
    card = f["card_id"].to_numpy()
    out = {
        "auth_count_10m_now": np.zeros(n, dtype="float64"),
        "amount_sum_1h_now": np.zeros(n, dtype="float64"),
        "distinct_merchants_1h_now": np.zeros(n, dtype="float64"),
        "distinct_units_1h_now": np.zeros(n, dtype="float64"),
        "days_since_last_active": np.full(n, np.nan, dtype="float64"),
    }
    ten_min = 10 * 60 * 10**9
    one_hour = 3600 * 10**9
    starts = np.flatnonzero(np.r_[True, card[1:] != card[:-1]])
    ends = np.r_[starts[1:], n]
    for s, e in zip(starts, ends):
        for i in range(s, e):
            t = ts[i]
            lo10 = s + int(np.searchsorted(ts[s:i], t - ten_min, side="right"))
            lo1h = s + int(np.searchsorted(ts[s:i], t - one_hour, side="right"))
            out["auth_count_10m_now"][i] = i - lo10 + 1
            out["amount_sum_1h_now"][i] = float(amt[lo1h : i + 1].sum())
            out["distinct_merchants_1h_now"][i] = float(len(set(mer[lo1h : i + 1])))
            out["distinct_units_1h_now"][i] = float(len(set(unit[lo1h : i + 1])))
            if i > s:
                out["days_since_last_active"][i] = (t - ts[i - 1]) / 86400e9
    roll = pd.DataFrame(out)
    roll.insert(0, "transaction_id", f["transaction_id"].to_numpy())
    return roll


def build(labels, stats, fact, cards, merchants, label_as_of):
    """Point-in-time training set (labels + FEATURES) for mature authorizations.

    Returns (frame, report). `frame` columns:
      transaction_id, card_id, event_timestamp, is_fraud, label_as_of, FEATURES...
    """
    as_of = pd.Timestamp(label_as_of)
    cutoff = mature_cutoff(as_of)

    lab = labels.copy()
    lab["event_timestamp"] = pd.to_datetime(lab["event_timestamp"])
    lab["is_fraud"] = lab["is_fraud"].astype(bool)
    total = len(lab)
    lab = lab[lab["event_timestamp"] < cutoff].copy()
    immature_dropped = total - len(lab)

    fx = fact[
        [
            "transaction_id",
            "merchant_id",
            "txn_unit",
            "channel",
            "auth_method",
            "currency",
        ]
    ].drop_duplicates("transaction_id")
    df = lab.merge(fx, on="transaction_id", how="left", validate="one_to_one")
    no_fact = int(df["merchant_id"].isna().sum())
    df = df[df["merchant_id"].notna()].copy()

    st = stats[["card_id", "stats_ts", *STATS_FEATURES]].copy()
    st["stats_ts"] = pd.to_datetime(st["stats_ts"])
    st = st.sort_values(["stats_ts", "card_id"]).drop_duplicates(["card_id", "stats_ts"], keep="last")
    df = df.sort_values(["event_timestamp", "card_id"]).reset_index(drop=True)
    df = pd.merge_asof(
        df,
        st,
        left_on="event_timestamp",
        right_on="stats_ts",
        by="card_id",
        direction="backward",
        allow_exact_matches=True,
    )
    df = df.drop(columns=["stats_ts"])

    roll = _rolling_windows(fact)
    df = df.merge(roll, on="transaction_id", how="left", validate="one_to_one")

    c = cards[["card_id", "issue_ts"]].copy()
    c["issue_ts"] = pd.to_datetime(c["issue_ts"])
    c = c.drop_duplicates("card_id", keep="last")
    df = df.merge(c, on="card_id", how="left", validate="many_to_one")

    m = merchants[["merchant_id", "is_online"]].drop_duplicates("merchant_id", keep="last")
    m = m.rename(columns={"is_online": "merchant_is_online"})
    df = df.merge(m, on="merchant_id", how="left", validate="many_to_one")
    df["merchant_is_online"] = df["merchant_is_online"].fillna(False).astype("float64")

    df["amount"] = df["amount_vnd"].astype("float64")
    df["amount_to_avg_ratio"] = df["amount"] / df["avg_amount_90d"].replace(0.0, np.nan)
    df["days_since_card_issue"] = (
        (df["event_timestamp"] - df["issue_ts"]).dt.total_seconds() / 86400.0
    ).clip(lower=0.0)
    df["is_ecom"] = (df["channel"] == "ecom").astype("float64")
    df["is_foreign"] = (df["currency"] != "VND").astype("float64")
    df["is_night"] = (df["event_timestamp"].dt.hour < 6).astype("float64")
    df["is_otp"] = (df["auth_method"] == "3ds_otp").astype("float64")

    out = df[
        ["transaction_id", "card_id", "event_timestamp", "is_fraud", "label_as_of", *FEATURES]
    ].copy()
    for name in FEATURES:
        out[name] = out[name].astype("float64")

    report = {
        "label_rows": int(total),
        "immature_dropped": int(immature_dropped),
        "labels_without_fact": int(no_fact),
        "rows": int(len(out)),
        "frauds": int(out["is_fraud"].sum()),
        "cards": int(out["card_id"].nunique()),
        "mature_cutoff": str(cutoff),
        "min_ts": str(out["event_timestamp"].min()),
        "max_ts": str(out["event_timestamp"].max()),
    }
    return out, report
