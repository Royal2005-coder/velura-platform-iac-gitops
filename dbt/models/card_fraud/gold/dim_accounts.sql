-- Gold dimension: current-state bank accounts.
{{ config(materialized='table', tags=['card-fraud', 'card-fraud-gold', 'gold']) }}

select
    account_id,
    customer_id,
    account_type,
    status,
    credit_limit,
    open_ts,
    _cdc_ts_ms,
    _silver_built_at
from {{ ref('silver_accounts') }}
