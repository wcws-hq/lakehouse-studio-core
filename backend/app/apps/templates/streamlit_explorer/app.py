# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

import pandas as pd
import streamlit as st

import lakehouse

st.set_page_config(page_title="Warehouse explorer", layout="wide")
st.title("Warehouse explorer")


@st.cache_data(ttl=30)
def table_names() -> list[str]:
    return lakehouse.tables()


@st.cache_data(ttl=30)
def load_rows(table: str, limit: int) -> pd.DataFrame:
    return lakehouse.table_rows(table, limit).to_dataframe()


@st.cache_data(ttl=30)
def count_rows(table: str) -> int:
    return int(lakehouse.query(f"select count(*) from {lakehouse.quote_identifier(table)}").rows[0][0])


try:
    names = table_names()
except lakehouse.LakehouseError as e:
    st.error(str(e))
    st.stop()

if not names:
    st.info("The warehouse has no tables yet.")
    st.stop()

with st.sidebar:
    table = st.selectbox("Table", names, index=names.index("sales_by_franchise") if "sales_by_franchise" in names else 0)
    limit = st.slider("Rows to load", min_value=10, max_value=1000, value=100, step=10)
    if st.button("Reload"):
        st.cache_data.clear()
        st.rerun()

df = load_rows(table, limit)
total = count_rows(table)
st.caption(f"`{table}`: showing {len(df):,} of {total:,} rows, {len(df.columns)} columns")

rows_tab, chart_tab, columns_tab = st.tabs(["Rows", "Chart", "Columns"])

with rows_tab:
    st.dataframe(df, width="stretch", hide_index=True)

with chart_tab:
    numeric = list(df.select_dtypes("number").columns)
    if not numeric:
        st.info("This table has no numeric columns to chart.")
    else:
        left, middle, right = st.columns(3)
        x = left.selectbox("X axis", list(df.columns))
        ys = middle.multiselect("Values", [c for c in numeric if c != x], default=[c for c in numeric if c != x][:1])
        kind = right.radio("Chart", ["Bar", "Line", "Area"], horizontal=True)
        if ys:
            chart = {"Bar": st.bar_chart, "Line": st.line_chart, "Area": st.area_chart}[kind]
            chart(df, x=x, y=ys)
        else:
            st.info("Pick at least one numeric column.")

with columns_tab:
    summary = pd.DataFrame({
        "column": df.columns,
        "type": [str(t) for t in df.dtypes],
        "nulls": [int(df[c].isna().sum()) for c in df.columns],
        "distinct": [int(df[c].nunique()) for c in df.columns],
    })
    st.dataframe(summary, width="stretch", hide_index=True)
