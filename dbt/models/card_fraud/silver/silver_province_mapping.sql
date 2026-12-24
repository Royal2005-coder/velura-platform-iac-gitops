-- Deduplicated province mapping reference (63 old -> 34 new units).
{{ config(materialized='table', tags=['card-fraud', 'card-fraud-silver', 'silver']) }}

with ranked as (
    select
        old_province_code,
        old_province_name,
        new_unit_code,
        new_unit_name,
        effective_from,
        __op,
        __ts_ms,
        row_number() over (
            partition by old_province_code
            order by __ts_ms desc,
                     case __op when 'd' then 3 when 'u' then 2 when 'c' then 1 else 0 end desc
        ) as rn
    from {{ source('lakehouse_card_fraud', 'core_banking_ref_province_mapping') }}
)
select
    old_province_code,
    old_province_name,
    new_unit_code,
    new_unit_name,
    effective_from,
    __ts_ms as _cdc_ts_ms,
    __op as _cdc_op,
    current_timestamp as _silver_built_at
from ranked
where rn = 1
  and __op <> 'd'
