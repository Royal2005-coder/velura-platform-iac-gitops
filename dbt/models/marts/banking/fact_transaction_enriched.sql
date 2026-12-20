-- Mart: transaction fact enriched with card/customer dimensions.
-- Column names must be aligned with the Delta gold tables when Trino is deployed.
select
    t.*,
    c.customer_id,
    k.card_id
from {{ source('lakehouse_banking', 'fact_transaction') }} as t
left join {{ source('lakehouse_banking', 'dim_customer') }} as c
    on t.customer_id = c.customer_id
left join {{ source('lakehouse_banking', 'dim_card') }} as k
    on t.card_id = k.card_id
