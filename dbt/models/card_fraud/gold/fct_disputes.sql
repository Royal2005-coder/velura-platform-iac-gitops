-- Gold fact: card disputes (fraud labels with reporting delay), one row per dispute_id.
{{ config(materialized='table', tags=['card-fraud', 'card-fraud-gold', 'gold']) }}

select
    dispute_id,
    transaction_id,
    reason_code,
    reported_ts,
    cast(from_unixtime(reported_ts / 1000000) as date) as reported_date,
    is_confirmed_fraud,
    case when is_confirmed_fraud then 1 else 0 end as confirmed_fraud_flag,
    _cdc_ts_ms,
    _silver_built_at
from {{ ref('silver_disputes') }}
