# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

import streamlit as st

st.set_page_config(page_title="Hello world")
st.title("Hello world")
st.write("This Streamlit app is running inside Lakehouse Studio. Edit app.py in the Source tab and Streamlit reruns on every save.")

name = st.text_input("Your name", value="there")
st.success(f"Hello, {name}!")
