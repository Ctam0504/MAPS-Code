"""
ui.pages.agent_studio
=====================
Trang 1: Điều phối & Giám sát Agent (Agent di chuyển, giao tiếp, dùng Tools & Output trên từng Tab riêng).
"""

import difflib
import os
from typing import Dict, List
import streamlit as st
import streamlit.components.v1 as components

import multi_agent_system.config as config
from multi_agent_system.main import DEFAULT_SYSTEM_MODE, SYSTEM_MODES
from ui.agent_arena import render_agent_arena_html
from ui.state_manager import (
    UIRunState,
    drain_events,
    start_demo_run,
    start_real_run,
)


STUDIO_CSS = """
<style>
.stTabs [data-baseweb="tab-list"] {
    gap: 8px;
    background: rgba(15, 23, 42, 0.45);
    padding: 6px 8px;
    border-radius: 12px;
    border: 1px solid rgba(148, 163, 184, 0.16);
}
.stTabs [data-baseweb="tab"] {
    border-radius: 8px;
    padding: 8px 16px;
    font-weight: 600;
}
.stTabs [aria-selected="true"] {
    background: rgba(56, 189, 248, 0.16) !important;
    border: 1px solid rgba(56, 189, 248, 0.45) !important;
}
.agent-card {
    padding: 14px 16px;
    border-radius: 12px;
    background: rgba(15, 23, 42, 0.55);
    border: 1px solid rgba(148, 163, 184, 0.2);
    margin-bottom: 12px;
}
.pill-row {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    margin: 6px 0 12px 0;
}
.pill {
    display: inline-block;
    padding: 3px 10px;
    border-radius: 999px;
    font-size: 12px;
    font-weight: 600;
    background: rgba(56, 189, 248, 0.15);
    border: 1px solid rgba(56, 189, 248, 0.35);
    color: #7dd3fc;
}
.pill-warn {
    background: rgba(251, 191, 36, 0.15);
    border-color: rgba(251, 191, 36, 0.4);
    color: #fde68a;
}
.pill-err {
    background: rgba(244, 63, 94, 0.16);
    border-color: rgba(244, 63, 94, 0.4);
    color: #fda4af;
}
.pill-ok {
    background: rgba(34, 197, 94, 0.16);
    border-color: rgba(34, 197, 94, 0.4);
    color: #86efac;
}
</style>
"""


def _get_run_state() -> UIRunState:
    if "run_state" not in st.session_state:
        st.session_state["run_state"] = UIRunState()
    return st.session_state["run_state"]


def _render_tool_calls(tool_calls: List[Dict]) -> None:
    if not tool_calls:
        return
    st.markdown("##### 🔧 Tools đã sử dụng")
    for idx, tc in enumerate(tool_calls, start=1):
        status = tc.get("status", "done")
        icon = "✅" if status == "done" else ("⏳" if status == "running" else "❌")
        tool_name = tc.get("tool", "unknown")
        ts = tc.get("timestamp", "")
        with st.expander(f"{icon} `#{idx}` **{tool_name}** — `{ts}`", expanded=(status == "running")):
            st.markdown(f"**Tham số:** `{tc.get('args', {})}`")
            if tc.get("result_preview"):
                st.markdown("**Kết quả trả về:**")
                st.code(tc["result_preview"], language="text")


def _line_diff_counts(old_text: str, new_text: str) -> tuple[int, int]:
    diff = list(difflib.unified_diff(old_text.splitlines(), new_text.splitlines(), lineterm=""))
    added = sum(1 for l in diff if l.startswith("+") and not l.startswith("+++"))
    removed = sum(1 for l in diff if l.startswith("-") and not l.startswith("---"))
    return added, removed


def _render_planner_tab(outputs: List[Dict], tool_calls: List[Dict]) -> None:
    if tool_calls:
        _render_tool_calls(tool_calls)
        st.divider()

    if not outputs:
        st.info("Chưa có output từ Planner Agent.")
        return

    for item in reversed(outputs):
        plan = item.get("plan", {})
        lang = str(plan.get("target_language", "N/A")).upper()
        files = plan.get("files", [])
        order = plan.get("execution_order", [])
        with st.container(border=True):
            h1, h2 = st.columns([3, 1])
            h1.markdown(f"#### 📐 {item.get('title', 'Kế hoạch')}")
            h2.caption(f"🕒 `{item.get('timestamp', '')}` | Vòng `{item.get('cycle', 0)}`")

            m1, m2, m3 = st.columns(3)
            m1.metric("Ngôn ngữ đích", lang)
            m2.metric("Số tệp thiết kế", len(files))
            m3.metric("Kiến trúc", plan.get("architecture_pattern", "N/A"))

            if order:
                pills = "".join(f"<span class='pill'>{i+1}. {fp}</span>" for i, fp in enumerate(order))
                st.markdown(f"**Thứ tự sinh file Topo:**<div class='pill-row'>{pills}</div>", unsafe_allow_html=True)

            if files:
                st.markdown("**Danh sách FileSpec:**")
                cols = st.columns(2)
                for idx, fs in enumerate(files):
                    with cols[idx % 2]:
                        with st.container(border=True):
                            st.markdown(f"**`{fs.get('filepath')}`** · `{fs.get('action', 'CREATE')}`")
                            st.caption(fs.get("purpose", ""))
                            st.markdown(f"*Interface:* `{fs.get('interface_summary', '')}`")
                            if fs.get("dependencies"):
                                st.markdown(f"*Deps:* `{fs.get('dependencies')}`")


def _render_coder_tab(outputs: List[Dict], initial_files: Dict[str, str]) -> None:
    if not outputs:
        st.info("Chưa có output từ Coder Agent.")
        return

    for item_idx, item in enumerate(reversed(outputs)):
        files = item.get("files", {})
        lang = item.get("language", "python")
        with st.container(border=True):
            h1, h2 = st.columns([3, 1])
            h1.markdown(f"#### 💻 {item.get('title', 'Mã nguồn')} ({len(files)} tệp)")
            h2.caption(f"🕒 `{item.get('timestamp', '')}` | Vòng `{item.get('cycle', 0)}`")

            if item.get("fixed_files"):
                st.success(f"Đã sửa: {', '.join(f'`{f}`' for f in item['fixed_files'])}")
            for adj in item.get("adjustment_logs", []):
                st.caption(f"• {adj}")

            if files:
                file_names = list(files.keys())
                sub_tabs = st.tabs([f"📄 {fp}" for fp in file_names])
                for s_tab, fp in zip(sub_tabs, file_names):
                    with s_tab:
                        code = files[fp]
                        orig = initial_files.get(fp, "")
                        added, removed = _line_diff_counts(orig, code)
                        badge_txt = f"🆕 Mới tạo (+{len(code.splitlines())} dòng)" if fp not in initial_files else f"✏️ So với bản gốc: +{added} / -{removed} dòng"
                        st.caption(badge_txt)
                        st.code(code, language=lang, line_numbers=True)


def _render_tester_tab(outputs: List[Dict]) -> None:
    if not outputs:
        st.info("Chưa có output từ Tester Agent.")
        return
    for item in reversed(outputs):
        test_code = item.get("test_code", "")
        lang = item.get("language", "python")
        with st.container(border=True):
            h1, h2 = st.columns([3, 1])
            h1.markdown(f"#### 🧪 {item.get('title', 'Test Harness')}")
            h2.caption(f"🕒 `{item.get('timestamp', '')}` | {len(test_code.splitlines())} dòng")
            st.code(test_code, language=lang, line_numbers=True)


def _render_reviewer_tab(outputs: List[Dict], tool_calls: List[Dict]) -> None:
    if tool_calls:
        _render_tool_calls(tool_calls)
        st.divider()

    if not outputs:
        st.info("Chưa có phán quyết từ Reviewer Agent.")
        return

    for item in reversed(outputs):
        target = item.get("target", "N/A")
        err_cat = item.get("error_category", "NONE")
        with st.container(border=True):
            h1, h2 = st.columns([3, 1])
            h1.markdown(f"#### ⚖️ {item.get('title', 'Phán quyết')}")
            h2.caption(f"🕒 `{item.get('timestamp', '')}` | Vòng `{item.get('cycle', 0)}`")

            st.markdown(
                f"<div class='pill-row'>"
                f"<span class='pill pill-err'>Đối tượng sai: {target}</span>"
                f"<span class='pill pill-warn'>Phân loại: {err_cat}</span>"
                f"</div>",
                unsafe_allow_html=True,
            )
            st.markdown(f"**Nguyên nhân:** {item.get('root_cause', '')}")
            st.info(f"**Chỉ thị sửa đổi:** {item.get('instructions', '')}")
            if item.get("failed_files"):
                st.markdown(f"**Tệp liên quan:** {', '.join(f'`{f}`' for f in item['failed_files'])}")
            if item.get("auto_fix_note"):
                st.warning(f"🔄 **Coordinator Auto-Fix:** {item['auto_fix_note']}")


def _render_sandbox_tab(outputs: List[Dict]) -> None:
    if not outputs:
        st.info("Chưa có kết quả thực thi từ Sandbox Engine.")
        return

    for item in reversed(outputs):
        status = item.get("status", "UNKNOWN")
        ok = status == "SUCCESS"
        with st.container(border=True):
            h1, h2 = st.columns([3, 1])
            h1.markdown(f"#### {'✅' if ok else '❌'} {item.get('title', 'Sandbox')}")
            h2.caption(f"🕒 `{item.get('timestamp', '')}`")
            st.markdown(
                f"<div class='pill-row'>"
                f"<span class='pill {'pill-ok' if ok else 'pill-err'}'>Trạng thái: {status}</span>"
                f"<span class='pill'>Exit Code: {item.get('exit_code', 0)}</span>"
                f"<span class='pill'>Thời gian: {item.get('execution_time_ms', 0):.1f} ms</span>"
                f"</div>",
                unsafe_allow_html=True,
            )
            if item.get("stdout"):
                st.markdown("**STDOUT**")
                st.code(item["stdout"], language="text")
            if item.get("stderr"):
                st.markdown("**STDERR**")
                st.code(item["stderr"], language="text")


@st.fragment(run_every=0.8)
def _live_arena_and_tabs() -> None:
    run_state = _get_run_state()
    drain_events(run_state)

    if run_state.just_finished:
        run_state.just_finished = False
        if run_state.run_summary:
            if run_state.run_summary.get("success"):
                st.toast("🎉 Hệ thống đã hoàn tất thành công!", icon="✅")
            else:
                st.toast("🏁 Đã kết thúc (đạt ngưỡng vòng lặp tối đa).", icon="⚠️")
        st.rerun()

    if run_state.error:
        st.error(f"❌ **ĐÃ DỪNG DO LỖI:** {run_state.error}")

    if run_state.run_summary:
        summary = run_state.run_summary
        c_banner, c_link = st.columns([4, 1.3])
        with c_banner:
            if summary.get("success"):
                st.success(
                    f"🎉 **KẾT THÚC THÀNH CÔNG!** Vượt qua kiểm thử sau **{summary.get('total_cycles')}** vòng "
                    f"({summary.get('execution_time_seconds')}s) · Ngôn ngữ: `{str(summary.get('target_language', '')).upper()}`"
                )
            else:
                st.error(
                    f"🏁 **ĐÃ KẾT THÚC (ĐẠT NGƯỠNG TỐI ĐA):** Hệ thống đã chạy hết **{summary.get('total_cycles')}**/{run_state.max_cycles} vòng "
                    f"({summary.get('execution_time_seconds')}s) nhưng chưa vượt qua toàn bộ kiểm thử."
                )
        with c_link:
            if "results_page" in st.session_state:
                st.page_link(st.session_state["results_page"], label="📁 Xem Folder Kết Quả", use_container_width=True)

    # 1. Sân khấu Agent di chuyển & giao tiếp
    arena_html = render_agent_arena_html(
        agent_states=run_state.agent_states,
        latest_comm=run_state.latest_comm,
        comm_history=run_state.comm_history,
        current_cycle=run_state.current_cycle,
        max_cycles=run_state.max_cycles,
        is_running=run_state.is_running,
        run_summary=run_state.run_summary,
    )
    components.html(arena_html, height=425, scrolling=False)

    # 2. Luồng giao tiếp gần nhất
    with st.expander(f"📡 Lịch sử giao tiếp giữa các Agent ({len(run_state.comm_history)} thông điệp)", expanded=False):
        if not run_state.comm_history:
            st.caption("Chưa có thông điệp giao tiếp nào.")
        else:
            for msg in reversed(run_state.comm_history[-20:]):
                st.markdown(
                    f"`[{msg.get('timestamp', '')}]` "
                    f"**{str(msg.get('from_agent', '')).upper()}** ➜ "
                    f"**{str(msg.get('to_agent', '')).upper()}** "
                    f"*(Vòng {msg.get('cycle', 0)})*: {msg.get('message', '')}"
                )

    # 3. Output của từng Agent hiển thị trên tab riêng
    st.subheader("📑 Output chi tiết theo từng Agent")
    p_cnt = len(run_state.agent_outputs["planner"])
    c_cnt = len(run_state.agent_outputs["coder"])
    t_cnt = len(run_state.agent_outputs["tester"])
    r_cnt = len(run_state.agent_outputs["reviewer"])
    s_cnt = len(run_state.agent_outputs["sandbox"])

    tab_p, tab_c, tab_t, tab_r, tab_s = st.tabs([
        f"📐 Planner ({p_cnt})",
        f"💻 Coder ({c_cnt})",
        f"🧪 Tester ({t_cnt})",
        f"⚖️ Reviewer ({r_cnt})",
        f"⚙️ Sandbox ({s_cnt})",
    ])

    with tab_p:
        _render_planner_tab(run_state.agent_outputs["planner"], run_state.tool_calls["planner"])
    with tab_c:
        _render_coder_tab(run_state.agent_outputs["coder"], run_state.initial_files)
    with tab_t:
        _render_tester_tab(run_state.agent_outputs["tester"])
    with tab_r:
        _render_reviewer_tab(run_state.agent_outputs["reviewer"], run_state.tool_calls["reviewer"])
    with tab_s:
        _render_sandbox_tab(run_state.agent_outputs["sandbox"])


def render_page() -> None:
    st.markdown(STUDIO_CSS, unsafe_allow_html=True)
    run_state = _get_run_state()

    st.title("🤖 MAPS-Code: Multi-Agent Studio")
    st.caption("Theo dõi trực tiếp các Agent di chuyển, sử dụng Tools, giao tiếp và Output riêng của từng Agent.")

    with st.sidebar:
        st.header("⚙️ Cấu hình tác vụ")
        task_prompt = st.text_area(
            "Yêu cầu bài toán (Task Goal)",
            placeholder="Ví dụ: Viết thư viện quản lý ma trận đa tệp kèm unit test...",
            height=110,
        )
        mode = st.selectbox(
            "Chế độ hệ thống",
            options=list(SYSTEM_MODES.keys()),
            index=list(SYSTEM_MODES.keys()).index(DEFAULT_SYSTEM_MODE),
        )
        lang_choice = st.selectbox("Ngôn ngữ đích", options=["Tự động", "python", "java", "c"], index=0)
        max_cycles = st.slider("Số vòng tự sửa lỗi tối đa", min_value=1, max_value=10, value=config.MAX_SELF_CORRECTION_CYCLES)
        input_folder = st.text_input("Thư mục Input (tùy chọn)", value="")
        output_dir = st.text_input("Thư mục Kết quả (Output)", value=run_state.output_dir or config.DEFAULT_OUTPUT_DIR)

        col_opt1, col_opt2 = st.columns(2)
        use_shared_mem = col_opt1.checkbox("Shared Memory", value=config.ENABLE_SHARED_MEMORY)
        use_docker = col_opt2.checkbox("Docker Sandbox", value=config.SANDBOX_USE_DOCKER)

        col_btn1, col_btn2 = st.columns(2)
        run_clicked = col_btn1.button("🚀 Chạy thật", type="primary", use_container_width=True, disabled=run_state.is_running)
        demo_clicked = col_btn2.button("🎬 Demo", use_container_width=True, disabled=run_state.is_running)

        if run_state.is_running:
            if st.button("⏹️ Dừng mô phỏng", use_container_width=True):
                run_state.stop_flag.set()
                run_state.is_running = False

        if run_clicked:
            if not task_prompt.strip():
                st.warning("Vui lòng nhập yêu cầu bài toán trước khi chạy.")
            else:
                mode_cfg = SYSTEM_MODES[mode]
                target_out = output_dir.strip() or (input_folder.strip() if input_folder.strip() else config.DEFAULT_OUTPUT_DIR)
                st.session_state["active_output_dir"] = os.path.abspath(target_out)
                start_real_run(
                    run_state=run_state,
                    task_prompt=task_prompt.strip(),
                    enabled_agents=mode_cfg["enabled_agents"],
                    enable_reviewer_tools=mode_cfg["reviewer_tools"],
                    enable_reviewer_skills=mode_cfg["reviewer_skills"],
                    input_folder=input_folder.strip() or None,
                    output_dir=target_out,
                    target_language=None if lang_choice == "Tự động" else lang_choice,
                    max_cycles=max_cycles,
                    use_docker=use_docker,
                    enable_shared_memory=use_shared_mem,
                )
                st.rerun()

        if demo_clicked:
            target_out = output_dir.strip() or config.DEFAULT_OUTPUT_DIR
            st.session_state["active_output_dir"] = os.path.abspath(target_out)
            start_demo_run(run_state=run_state, output_dir=target_out)
            st.rerun()

    _live_arena_and_tabs()
