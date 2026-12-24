-- Deduplicated current-state accounts (one row per account_id).
{{ config(materialized='table', tags=['card-fraud', 'card-fraud-silver', 'silver']) }}

with ranked as (
    select
        account_id,
        customer_id,
        account_type,
        status,
        credit_limit,
        open_ts,
        __op,
        __ts_ms,
        row_number() over (
            partition by account_id
            order by __ts_ms desc,
                     case __op when 'd' then 3 when 'u' then 2 when 'c' then 1 else 0 end desc
        ) as rn
    from {{ source('lakehouse_card_fraud', 'core_banking_accounts') }}
)
select
    account_id,
    customer_id,
    account_type,
    status,
    credit_limit,
    open_ts,
    __ts_ms as _cdc_ts_ms,
    __op as _cdc_op,
    current_timestamp as _silver_built_at
from ranked
where rn = 1
  and __op <> 'd'
