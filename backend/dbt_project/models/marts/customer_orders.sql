with orders as (
    select * from {{ ref('stg_orders') }}
    where status = 'completed'
),

per_customer as (
    select
        customer_id,
        count(*) as completed_orders,
        sum(amount) as lifetime_value,
        min(ordered_at) as first_order_at,
        max(ordered_at) as last_order_at
    from orders
    group by customer_id
)

select
    c.customer_id,
    c.customer_name,
    c.region,
    coalesce(p.completed_orders, 0) as completed_orders,
    coalesce(p.lifetime_value, 0) as lifetime_value,
    p.first_order_at,
    p.last_order_at
from {{ ref('stg_customers') }} as c
left join per_customer as p using (customer_id)
