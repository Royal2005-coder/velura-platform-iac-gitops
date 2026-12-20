-- Mart: daily card transaction statistics used by fraud monitoring dashboards.
select
    txn_date,
    count(*) as txn_count,
    count(distinct card_id) as active_cards,
    sum(amount) as total_amount
from {{ source('lakehouse_banking', 'feat_card_txn_stats_daily') }}
group by txn_date
