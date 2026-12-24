-- Deduplicated current-state customers (one row per customer_id, tombstones removed).
-- Fixes G1/G2/G3: bronze is append-only and the snapshot was replayed 1-3x per key;
-- __deleted is '' on snapshot rows so it is normalised before the tombstone filter.
{{ config(materialized='table', tags=['card-fraud', 'card-fraud-silver', 'silver']) }}

with ranked as (
    select
        customer_id,
        full_name,
        dob,
        city,
        income_band,
        kyc_level,
        risk_tier,
        updated_ts,
        __op,
        __ts_ms,
        coalesce(nullif(lower(trim(__deleted)), ''), 'false') = 'true' as is_deleted,
        row_number() over (
            partition by customer_id
            order by __ts_ms desc, updated_ts desc,
                     case __op when 'd' then 3 when 'u' then 2 when 'c' then 1 else 0 end desc
        ) as rn
    from {{ source('lakehouse_card_fraud', 'core_banking_customers') }}
)
select
    customer_id,
    full_name,
    dob,
    city,
    income_band,
    kyc_level,
    risk_tier,
    updated_ts,
    __ts_ms as _cdc_ts_ms,
    __op as _cdc_op,
    current_timestamp as _silver_built_at
from ranked
where rn = 1
  and is_deleted = false
  and __op <> 'd'
