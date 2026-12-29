select franchise, sum(quantity * unit_price) as revenue
from {{ ref('sales_transactions') }}
group by franchise
