-- depends_on: {{ ref('raw_customers') }}
select
    customer_id,
    full_name as customer_name,
    region,
    signed_up_at
from {{ source('raw', 'customers') }}
