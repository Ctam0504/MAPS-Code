"""
app.py
======
Điểm khởi chạy giao diện Web Streamlit cho hệ thống MAPS-Code Multi-Agent.
Chạy bằng lệnh:
    streamlit run app.py
"""

import os
import sys

sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))

import streamlit as st
from ui.pages import agent_studio, results_folder


st.set_page_config(
    page_title="MAPS-Code Multi-Agent Studio",
    page_icon="🤖",
    layout="wide",
    initial_sidebar_state="expanded",
)

studio_page = st.Page(
    agent_studio.render_page,
    title="Agent Studio (Giao tiếp & Output)",
    icon="🤖",
    url_path="studio",
    default=True,
)
results_page = st.Page(
    results_folder.render_page,
    title="Folder Kết Quả",
    icon="📁",
    url_path="results",
)
st.session_state["results_page"] = results_page

pg = st.navigation([studio_page, results_page])
pg.run()
