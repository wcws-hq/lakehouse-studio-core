{% macro money(column_name, scale=2) -%}
    round(cast({{ column_name }} as decimal(18, {{ scale }})), {{ scale }})
{%- endmacro %}
