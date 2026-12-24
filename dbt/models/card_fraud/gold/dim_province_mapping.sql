-- Gold dimension: province mapping reference (63 old units -> 34 new units).
{{ config(materialized='table', tags=['card-fraud', 'card-fraud-gold', 'gold']) }}

select
    old_province_code,
    old_province_name,
    new_unit_code,
    new_unit_name,
    effective_from,
    _cdc_ts_ms,
    _silver_built_at
from {{ ref('silver_province_mapping') }}
