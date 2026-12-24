-- Deduplicated current-state cards (one row per card_id).
{{ config(materialized='table', tags=['card-fraud', 'card-fraud-silver', 'silver']) }}

with ranked as (
    select
        card_id,
        account_id,
        card_type,
        network,
        status,
        expiry_month,
        issue_ts,
        __op,
        __ts_ms,
        row_number() over (
            partition by card_id
            order by __ts_ms desc,
                     case __op when 'd' then 3 when 'u' then 2 when 'c' then 1 else 0 end desc
        ) as rn
    from {{ source('lakehouse_card_fraud', 'core_banking_cards') }}
)
select
    card_id,
    account_id,
    card_type,
    network,
    status,
    expiry_month,
    issue_ts,
    __ts_ms as _cdc_ts_ms,
    __op as _cdc_op,
    current_timestamp as _silver_built_at
from ranked
where rn = 1
  and __op <> 'd'
