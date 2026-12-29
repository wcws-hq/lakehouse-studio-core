# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

import streamlit as st

import lakehouse

st.set_page_config(page_title="My app")
st.title("My app")
st.write("Edit app.py in the Source tab. Streamlit reruns on every save.")

# lakehouse.query() sends SQL to Lakehouse Studio and returns the rows.
result = lakehouse.query("select count(*) as tables from information_schema.tables where table_schema = 'main'")
st.metric("Tables in the warehouse", result.rows[0][0])
