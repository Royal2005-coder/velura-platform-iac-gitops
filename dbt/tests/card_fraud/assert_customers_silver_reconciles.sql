{{ config(tags=['card-fraud', 'card-fraud-silver']) }}
-- Reconciliation: silver_customers must equal the number of customers that are
-- alive in bronze after the latest-version dedupe (snapshot replay collapsed).
with ranked as (
    select
        customer_id,
        __op,
        coalesce(nullif(lower(trim(__deleted)), ''), 'false') = 'true' as is_deleted,
        row_number() over (
            partition by customer_id
            order by __ts_ms desc, updated_ts desc,
                     case __op when 'd' then 3 when 'u' then 2 when 'c' then 1 else 0 end desc
        ) as rn
    from {{ source('lakehouse_card_fraud', 'core_banking_customers') }}
),
expected as (
    select count(*) as n
    from ranked
    where rn = 1 and is_deleted = false and __op <> 'd'
),
actual as (
    select count(*) as n from {{ ref('silver_customers') }}
)
select actual.n as silver_rows, expected.n as expected_rows
from actual cross join expected
where actual.n <> expected.n
