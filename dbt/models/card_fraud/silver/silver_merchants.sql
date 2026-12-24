-- Deduplicated current-state merchants (one row per merchant_id).
{{ config(materialized='table', tags=['card-fraud', 'card-fraud-silver', 'silver']) }}

with ranked as (
    select
        merchant_id,
        merchant_name,
        mcc,
        city,
        country,
        is_online,
        __op,
        __ts_ms,
        row_number() over (
            partition by merchant_id
            order by __ts_ms desc,
                     case __op when 'd' then 3 when 'u' then 2 when 'c' then 1 else 0 end desc
        ) as rn
    from {{ source('lakehouse_card_fraud', 'core_banking_merchants') }}
)
select
    merchant_id,
    merchant_name,
    mcc,
    city,
    country,
    is_online,
    __ts_ms as _cdc_ts_ms,
    __op as _cdc_op,
    current_timestamp as _silver_built_at
from ranked
where rn = 1
  and __op <> 'd'
