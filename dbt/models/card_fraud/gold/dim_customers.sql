-- Gold dimension: current-state customers (one row per customer_id).
-- PII columns are declared in schema.yml meta.pii and exposed masked through
-- v_customers_masked for non-privileged consumers.
{{ config(materialized='table', tags=['card-fraud', 'card-fraud-gold', 'gold']) }}

select
    customer_id,
    full_name,
    dob,
    city,
    income_band,
    kyc_level,
    risk_tier,
    updated_ts,
    _cdc_ts_ms,
    _silver_built_at
from {{ ref('silver_customers') }}
