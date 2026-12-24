-- Gold mart: customer 360 with account/card footprint and credit exposure.
{{ config(materialized='table', tags=['card-fraud', 'card-fraud-gold', 'gold']) }}

select
    c.customer_id,
    c.city,
    c.income_band,
    c.kyc_level,
    c.risk_tier,
    count(distinct a.account_id) as n_accounts,
    count(distinct k.card_id) as n_cards,
    coalesce(sum(a.credit_limit), 0) as total_credit_limit
from {{ ref('dim_customers') }} as c
left join {{ ref('dim_accounts') }} as a
    on a.customer_id = c.customer_id
left join {{ ref('dim_cards') }} as k
    on k.account_id = a.account_id
group by 1, 2, 3, 4, 5
