-- Fails if any staged order has a negative amount.
select order_id, amount
from {{ ref('stg_orders') }}
where amount < 0
