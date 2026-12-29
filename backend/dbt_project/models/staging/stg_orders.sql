-- depends_on: {{ ref('raw_orders') }}
select
    order_id,
    customer_id,
    status,
    {{ money('amount') }} as amount,
    ordered_at
from {{ source('raw', 'orders') }}
where amount >= {{ var('min_order_amount') }}
