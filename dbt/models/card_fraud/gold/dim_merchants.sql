-- Gold dimension: current-state merchants.
{{ config(materialized='table', tags=['card-fraud', 'card-fraud-gold', 'gold']) }}

select
    merchant_id,
    merchant_name,
    mcc,
    city,
    country,
    is_online,
    _cdc_ts_ms,
    _silver_built_at
from {{ ref('silver_merchants') }}
