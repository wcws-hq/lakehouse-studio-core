# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

import streamlit as st

import lakehouse

st.set_page_config(page_title="SQL runner", layout="wide")
st.title("SQL runner")

DEFAULT_SQL = "select franchise, revenue\nfrom sales_by_franchise\norder by revenue desc"

with st.sidebar:
    st.subheader("Tables")
    try:
        for name in lakehouse.tables():
            st.code(name, language=None)
    except lakehouse.LakehouseError as e:
        st.error(str(e))

statement = st.text_area("SQL", value=DEFAULT_SQL, height=160)
row_limit = st.number_input("Row limit", min_value=1, max_value=100000, value=1000, step=100)

if st.button("Run", type="primary"):
    try:
        st.session_state["result"] = lakehouse.query(statement, int(row_limit))
        st.session_state["error"] = None
    except lakehouse.LakehouseError as e:
        st.session_state["result"] = None
        st.session_state["error"] = str(e)

if st.session_state.get("error"):
    st.error(st.session_state["error"])

result = st.session_state.get("result")
if result is not None:
    df = result.to_dataframe()
    note = " (truncated at the row limit)" if result.truncated else ""
    st.caption(f"{len(df):,} rows{note} in {result.duration_ms} ms")
    st.dataframe(df, width="stretch", hide_index=True)
    st.download_button("Download CSV", df.to_csv(index=False).encode(), file_name="result.csv", mime="text/csv")
