-- Staging view over the lakehouse silver table (generated sources in dbt/models/sources.yml).
select *
from {{ source('lakehouse_banking', 'stg_transactions') }}
