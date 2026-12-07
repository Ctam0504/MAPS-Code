"""
ui.pages.results_folder
=======================
Trang 2 (Trang riêng): Trình duyệt Folder Kết Quả & So sánh Diff (+X / -Y) với bản gốc.
"""

import difflib
import html
import io
import os
import zipfile
from datetime import datetime
from typing import Dict, List, Optional, Tuple

import streamlit as st
import streamlit.components.v1 as components
import multi_agent_system.config as config
from ui.state_manager import drain_events


EXT_LANG_MAP = {
    ".py": "python",
    ".java": "java",
    ".c": "c",
    ".h": "c",
    ".cpp": "cpp",
    ".json": "json",
    ".jsonl": "json",
    ".md": "markdown",
    ".txt": "text",
    ".yaml": "yaml",
    ".yml": "yaml",
}


def _scan_folder(folder_path: str) -> List[Tuple[str, int, str]]:
    """Quét toàn bộ tệp trong thư mục kết quả (trả về rel_path, size_bytes, mtime_str)."""
    results: List[Tuple[str, int, str]] = []
    if not folder_path or not os.path.isdir(folder_path):
        return results

    for root, dirs, files in os.walk(folder_path):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d != "__pycache__")
        for fname in sorted(files):
            if fname.startswith("."):
                continue
            full_p = os.path.join(root, fname)
            rel_p = os.path.relpath(full_p, folder_path).replace("\\", "/")
            try:
                stat = os.stat(full_p)
                mtime = datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S")
                results.append((rel_p, stat.st_size, mtime))
            except OSError:
                continue
    return results


def _build_zip_bytes(folder_path: str, file_list: List[Tuple[str, int, str]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for rel_p, _, _ in file_list:
            full_p = os.path.join(folder_path, rel_p)
            if os.path.isfile(full_p):
                zf.write(full_p, arcname=rel_p)
    buf.seek(0)
    return buf.getvalue()


def _file_icon(rel_p: str) -> str:
    ext = os.path.splitext(rel_p)[1].lower()
    if ext == ".py":
        return "🐍"
    if ext == ".java":
        return "☕"
    if ext in {".c", ".h", ".cpp"}:
        return "🔧"
    if ext == ".md":
        return "📊"
    if ext in {".json", ".jsonl"}:
        return "🧾"
    return "📄"


def _get_original_content(
    rel_p: str,
    initial_files: Dict[str, str],
    orig_folder: Optional[str],
    output_folder: str,
    coder_draft_files: Dict[str, str],
    compare_mode: str,
) -> Optional[str]:
    if compare_mode == "coder_draft":
        return coder_draft_files.get(rel_p)

    if rel_p in initial_files:
        return initial_files[rel_p]

    if (
        orig_folder
        and os.path.isdir(orig_folder)
        and os.path.abspath(orig_folder) != os.path.abspath(output_folder)
    ):
        candidate = os.path.join(orig_folder, rel_p)
        if os.path.isfile(candidate):
            try:
                with open(candidate, "r", encoding="utf-8", errors="replace") as fp:
                    return fp.read()
            except OSError:
                return None
    return None


def _compute_diff_stats(orig_text: Optional[str], new_text: str) -> Tuple[str, int, int]:
    """Trả về (status: 'new'|'modified'|'unchanged', added_lines, removed_lines)."""
    if orig_text is None:
        return "new", len(new_text.splitlines()), 0
    if orig_text == new_text:
        return "unchanged", 0, 0
    diff = list(difflib.unified_diff(orig_text.splitlines(), new_text.splitlines(), lineterm=""))
    added = sum(1 for l in diff if l.startswith("+") and not l.startswith("+++"))
    removed = sum(1 for l in diff if l.startswith("-") and not l.startswith("---"))
    return "modified", added, removed


def _build_unified_diff_text(rel_p: str, orig_text: Optional[str], new_text: str) -> str:
    old_lines = (orig_text or "").splitlines()
    new_lines = new_text.splitlines()
    diff_lines = list(
        difflib.unified_diff(
            old_lines,
            new_lines,
            fromfile=f"a/{rel_p} (Bản gốc)" if orig_text is not None else "/dev/null",
            tofile=f"b/{rel_p} (Kết quả)",
            lineterm="",
        )
    )
    return "\n".join(diff_lines)


def _render_unified_diff_html(rel_p: str, orig_text: Optional[str], new_text: str) -> Tuple[str, int]:
    diff_text = _build_unified_diff_text(rel_p, orig_text, new_text)
    if not diff_text:
        return (
            "<!DOCTYPE html><html><body style='margin:0;background:#0b1120;color:#94a3b8;"
            "font-family:Segoe UI,sans-serif;padding:16px;border-radius:10px;'>"
            "Không có sự thay đổi nào so với bản gốc.</body></html>",
            64,
        )

    rows_html = []
    old_ln = 0
    new_ln = 0
    lines = diff_text.splitlines()
    for line in lines:
        esc = html.escape(line)
        if line.startswith("+++") or line.startswith("---"):
            rows_html.append(f"<div class='diff-meta'>{esc}</div>")
        elif line.startswith("@@"):
            try:
                parts = line.split(" ")
                old_ln = abs(int(parts[1].split(",")[0])) - 1
                new_ln = abs(int(parts[2].split(",")[0])) - 1
            except Exception:
                pass
            rows_html.append(f"<div class='diff-hunk'>{esc}</div>")
        elif line.startswith("+"):
            new_ln += 1
            rows_html.append(
                f"<div class='diff-add'><span class='ln'></span><span class='ln'>{new_ln}</span><span class='code'>{esc}</span></div>"
            )
        elif line.startswith("-"):
            old_ln += 1
            rows_html.append(
                f"<div class='diff-del'><span class='ln'>{old_ln}</span><span class='ln'></span><span class='code'>{esc}</span></div>"
            )
        else:
            old_ln += 1
            new_ln += 1
            rows_html.append(
                f"<div class='diff-ctx'><span class='ln'>{old_ln}</span><span class='ln'>{new_ln}</span><span class='code'>{esc}</span></div>"
            )

    doc = f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8" />
<style>
  body {{ margin: 0; padding: 0; background: #0b1120; }}
  .diff-box {{
    font-family: Consolas, 'Courier New', monospace;
    font-size: 12.5px;
    line-height: 1.5;
    background: #0b1120;
    border: 1px solid rgba(148,163,184,0.22);
    border-radius: 10px;
    overflow-x: auto;
    padding: 8px 0;
    color: #e2e8f0;
  }}
  .diff-meta {{ padding: 3px 12px; color: #94a3b8; font-weight: 700; }}
  .diff-hunk {{ padding: 4px 12px; background: rgba(56,189,248,0.14); color: #7dd3fc; font-weight: 600; margin: 2px 0; }}
  .diff-add, .diff-del, .diff-ctx {{ display: flex; white-space: pre; padding: 1px 12px; }}
  .diff-add {{ background: rgba(34,197,94,0.18); color: #bbf7d0; }}
  .diff-del {{ background: rgba(244,63,94,0.20); color: #fecdd3; }}
  .diff-ctx {{ color: #cbd5e1; }}
  .ln {{ display: inline-block; width: 38px; color: #64748b; user-select: none; flex-shrink: 0; text-align: right; padding-right: 10px; }}
  .code {{ flex: 1; }}
</style>
</head>
<body>
  <div class="diff-box">{''.join(rows_html)}</div>
</body>
</html>"""
    height = min(560, max(120, len(lines) * 20 + 36))
    return doc, height


def render_page() -> None:
    st.title("📁 Folder Kết Quả (Output Workspace)")
    st.caption("Trang riêng để duyệt mã nguồn đầu ra, xem báo cáo và đối chiếu chỉnh sửa (+ / - dòng) so với bản gốc.")

    run_state = st.session_state.get("run_state")
    if run_state:
        drain_events(run_state)

    initial_files: Dict[str, str] = getattr(run_state, "initial_files", {}) if run_state else {}
    coder_outputs = run_state.agent_outputs.get("coder", []) if run_state else []
    coder_draft_files: Dict[str, str] = coder_outputs[0].get("files", {}) if coder_outputs else {}

    default_orig = (getattr(run_state, "input_folder", "") or "") if run_state else ""
    default_dir = st.session_state.get("active_output_dir", config.DEFAULT_OUTPUT_DIR)

    col_path, col_orig, col_refresh = st.columns([2.5, 2.5, 1])
    with col_path:
        folder_input = st.text_input("Đường dẫn thư mục kết quả (Output)", value=default_dir)
    with col_orig:
        orig_input = st.text_input("Thư mục bản gốc để so Diff (tùy chọn)", value=default_orig)
    with col_refresh:
        st.write("")
        st.write("")
        if st.button("🔄 Làm mới", use_container_width=True):
            st.rerun()

    folder_path = os.path.abspath(folder_input.strip()) if folder_input.strip() else config.DEFAULT_OUTPUT_DIR
    orig_folder = os.path.abspath(orig_input.strip()) if orig_input.strip() and os.path.isdir(orig_input.strip()) else None
    st.session_state["active_output_dir"] = folder_path

    q_cols = st.columns(3)
    if q_cols[0].button("📂 generated_workspace", use_container_width=True):
        st.session_state["active_output_dir"] = os.path.abspath(config.DEFAULT_OUTPUT_DIR)
        st.rerun()
    bench_dir = os.path.abspath(os.path.join(os.getcwd(), "benchmark_output"))
    if os.path.isdir(bench_dir) and q_cols[1].button("📂 benchmark_output", use_container_width=True):
        st.session_state["active_output_dir"] = bench_dir
        st.rerun()

    compare_options = {"input": "So với bản gốc (Input ban đầu)"}
    if coder_draft_files:
        compare_options["coder_draft"] = "So với bản nháp đầu tiên (Coder Vòng 0)"
    compare_mode = st.radio(
        "Mốc đối chiếu Diff",
        options=list(compare_options.keys()),
        format_func=lambda k: compare_options[k],
        horizontal=True,
    )

    if not os.path.isdir(folder_path):
        st.warning(f"⚠️ Thư mục `{folder_path}` chưa tồn tại. Hãy chạy một tác vụ (hoặc Demo) ở trang **Agent Studio** trước.")
        return

    files = _scan_folder(folder_path)
    if not files:
        st.info(f"Thư mục `{folder_path}` hiện đang trống.")
        return

    file_diffs: Dict[str, Tuple[str, int, int, Optional[str], str]] = {}
    total_added = 0
    total_removed = 0
    changed_count = 0

    for rel_p, _, _ in files:
        full_p = os.path.join(folder_path, rel_p)
        try:
            with open(full_p, "r", encoding="utf-8", errors="replace") as fp:
                content = fp.read()
        except OSError:
            content = ""
        orig_content = _get_original_content(
            rel_p=rel_p,
            initial_files=initial_files,
            orig_folder=orig_folder,
            output_folder=folder_path,
            coder_draft_files=coder_draft_files,
            compare_mode=compare_mode,
        )
        status, added, removed = _compute_diff_stats(orig_content, content)
        file_diffs[rel_p] = (status, added, removed, orig_content, content)
        if status in {"new", "modified"}:
            changed_count += 1
            total_added += added
            total_removed += removed

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Tổng số tệp", len(files))
    m2.metric("Tệp mới / đã sửa", changed_count)
    m3.metric("Thay đổi dòng", f"+{total_added} / -{total_removed}")
    with m4:
        st.write("")
        zip_bytes = _build_zip_bytes(folder_path, files)
        st.download_button(
            "⬇️ Tải toàn bộ (.zip)",
            data=zip_bytes,
            file_name=f"{os.path.basename(folder_path) or 'output'}.zip",
            mime="application/zip",
            use_container_width=True,
        )

    st.divider()

    left_col, right_col = st.columns([1.3, 2.5], gap="large")

    with left_col:
        st.subheader("🗂️ Danh sách tệp & Thay đổi")
        search_q = st.text_input("Lọc tên tệp", placeholder="Nhập tên tệp...", label_visibility="collapsed")
        filtered = [f for f in files if search_q.lower() in f[0].lower()] if search_q else files

        if not filtered:
            st.caption("Không tìm thấy tệp phù hợp.")
            return

        labels = []
        for rel_p, _, _ in filtered:
            status, added, removed, _, _ = file_diffs[rel_p]
            if status == "new":
                diff_tag = f"🆕 +{added}"
            elif status == "modified":
                diff_tag = f"✏️ +{added} -{removed}"
            else:
                diff_tag = "⚪ 0"
            labels.append(f"{_file_icon(rel_p)} {rel_p}  [{diff_tag}]")

        selected_idx = st.radio(
            "Chọn tệp để xem",
            options=range(len(filtered)),
            format_func=lambda i: labels[i],
            label_visibility="collapsed",
        )

    selected_rel, selected_size, selected_mtime = filtered[selected_idx]
    status, added, removed, orig_content, content = file_diffs[selected_rel]
    ext = os.path.splitext(selected_rel)[1].lower()
    lang = EXT_LANG_MAP.get(ext, "text")

    with right_col:
        h_col1, h_col2 = st.columns([3, 1])
        h_col1.subheader(f"{_file_icon(selected_rel)} `{selected_rel}`")
        if status == "new":
            h_col1.caption(f"🆕 **Tệp mới tạo** (`+{added}` dòng) · `{selected_size} bytes` · `{selected_mtime}`")
        elif status == "modified":
            h_col1.caption(f"✏️ **Đã chỉnh sửa** (`+{added} / -{removed}` dòng) · `{selected_size} bytes` · `{selected_mtime}`")
        else:
            h_col1.caption(f"⚪ **Không đổi** · `{selected_size} bytes` · `{selected_mtime}`")

        with h_col2:
            st.write("")
            st.download_button(
                "⬇️ Tải tệp này",
                data=content.encode("utf-8"),
                file_name=os.path.basename(selected_rel),
                mime="text/plain",
                use_container_width=True,
            )

        diff_html, diff_height = _render_unified_diff_html(selected_rel, orig_content, content)

        if ext == ".md":
            view_mode = st.radio("Chế độ hiển thị", ["Xem Markdown", f"🔀 Diff (+{added} / -{removed})", "Mã nguồn thô"], horizontal=True)
            if view_mode == "Xem Markdown":
                st.markdown(content)
            elif view_mode.startswith("🔀"):
                components.html(diff_html, height=diff_height, scrolling=True)
            else:
                st.code(content, language="markdown", line_numbers=True)
        else:
            view_tab1, view_tab2 = st.tabs([f"🔀 Diff (+{added} / -{removed})", "📄 Mã nguồn hoàn thiện"])
            with view_tab1:
                components.html(diff_html, height=diff_height, scrolling=True)
            with view_tab2:
                st.code(content, language=lang, line_numbers=True)
