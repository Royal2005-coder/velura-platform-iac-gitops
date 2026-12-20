-- Mart: transaction fact enriched with card/customer dimensions.
-- Explicit column list avoids duplicate names (fact already carries
-- customer_id/card_id); dimension attributes are aliased for analytics.
select
    t.transaction_id,
    t.customer_id,
    t.card_id,
    t.merchant_id,
    t.txn_ts,
    t.txn_date,
    t.amount_vnd,
    t.channel,
    t.currency,
    t.auth_method,
    t.txn_unit,
    t.status,
    c.full_name as customer_full_name,
    c.segment as customer_segment,
    c.province_code as customer_province_code,
    k.card_type,
    k.issue_ts as card_issue_ts
from {{ source('lakehouse_banking', 'fact_transaction') }} as t
left join {{ source('lakehouse_banking', 'dim_customer') }} as c
    on t.customer_id = c.customer_id
left join {{ source('lakehouse_banking', 'dim_card') }} as k
    on t.card_id = k.card_id
