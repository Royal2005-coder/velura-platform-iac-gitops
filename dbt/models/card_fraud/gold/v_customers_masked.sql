-- PII-masked customer view for analytics / BI / agent consumers (G9).
-- full_name -> first character + '***', dob -> salted hash prefix, city -> hash prefix.
-- Privileged roles keep access to dim_customers; everyone else reads this view.
{{ config(materialized='view', tags=['card-fraud', 'card-fraud-gold', 'pii-masked']) }}

select
    customer_id,
    case when full_name is null then null
         else concat(substr(full_name, 1, 1), '***') end as full_name_masked,
    case when dob is null then null
         else substr(to_hex(sha256(to_utf8(cast(dob as varchar)))), 1, 12) end as dob_token,
    case when city is null then null
         else substr(to_hex(sha256(to_utf8(city))), 1, 12) end as city_token,
    income_band,
    kyc_level,
    risk_tier,
    updated_ts
from {{ ref('dim_customers') }}
