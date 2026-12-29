{% docs customer_orders %}
One row per customer with their completed order history.

Only orders with status `completed` count towards `completed_orders` and
`lifetime_value`. Customers who have not completed an order are kept, with
zero counts and null timestamps, so the table can be used as a customer
dimension as well as a revenue summary.
{% enddocs %}
