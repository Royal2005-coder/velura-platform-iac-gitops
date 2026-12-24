{{ config(tags=['card-fraud', 'card-fraud-silver']) }}
-- Guards the G2 contract: on snapshot rows ('r') the Iceberg sink leaves
-- __deleted as the empty string; on streaming rows it is 'true' / 'false'.
-- Any row that breaks this must be normalised before the filter is trusted.
select __op,
       __deleted,
       count(*) as rows_affected
from {{ source('lakehouse_card_fraud', 'core_banking_customers') }}
where (__op = 'r' and __deleted is not null and trim(__deleted) <> '')
   or (__op <> 'r' and coalesce(trim(__deleted), '') not in ('true', 'false'))
group by 1, 2
