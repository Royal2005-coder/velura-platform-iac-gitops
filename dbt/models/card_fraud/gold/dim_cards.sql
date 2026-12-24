-- Gold dimension: current-state cards, carrying the owning customer_id.
{{ config(materialized='table', tags=['card-fraud', 'card-fraud-gold', 'gold']) }}

select
    k.card_id,
    k.account_id,
    a.customer_id,
    k.card_type,
    k.network,
    k.status,
    k.expiry_month,
    k.issue_ts,
    k._cdc_ts_ms,
    k._silver_built_at
from {{ ref('silver_cards') }} as k
left join {{ ref('silver_accounts') }} as a
    on k.account_id = a.account_id
