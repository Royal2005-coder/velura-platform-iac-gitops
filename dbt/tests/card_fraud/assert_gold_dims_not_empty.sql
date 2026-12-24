{{ config(tags=['card-fraud', 'card-fraud-gold']) }}
-- Control total: every gold dimension must contain rows (empty gold is a failure,
-- not a silent pass). Returns one row per empty dimension.
select 'dim_customers' as model, count(*) as n from {{ ref('dim_customers') }} having count(*) = 0
union all
select 'dim_accounts', count(*) from {{ ref('dim_accounts') }} having count(*) = 0
union all
select 'dim_cards', count(*) from {{ ref('dim_cards') }} having count(*) = 0
union all
select 'dim_merchants', count(*) from {{ ref('dim_merchants') }} having count(*) = 0
union all
select 'fct_disputes', count(*) from {{ ref('fct_disputes') }} having count(*) = 0
