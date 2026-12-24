{{ config(tags=['card-fraud', 'card-fraud-silver']) }}
-- Reconciliation: silver_disputes must equal the distinct alive dispute_id in bronze.
with expected as (
    select count(distinct dispute_id) as n
    from {{ source('lakehouse_card_fraud', 'core_banking_disputes') }}
    where __op <> 'd'
),
actual as (
    select count(*) as n from {{ ref('silver_disputes') }}
)
select actual.n as silver_rows, expected.n as expected_rows
from actual cross join expected
where actual.n <> expected.n
