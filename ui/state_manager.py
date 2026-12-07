"""
ui.state_manager
================
Quản lý trạng thái chạy nền (background thread + event queue) cho Streamlit UI,
hỗ trợ cả chạy thật MultiAgentCoordinator và chạy Demo mô phỏng luồng giao tiếp.
"""

import asyncio
import datetime
import os
import queue
import threading
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import multi_agent_system.config as config
from multi_agent_system.coordinator import MultiAgentCoordinator


DEFAULT_AGENT_STATES: Dict[str, Dict[str, Any]] = {
    "planner": {"state": "idle", "label": "Chờ lệnh", "tool": ""},
    "coder": {"state": "idle", "label": "Chờ lệnh", "tool": ""},
    "tester": {"state": "idle", "label": "Chờ lệnh", "tool": ""},
    "sandbox": {"state": "idle", "label": "Chờ lệnh", "tool": ""},
    "reviewer": {"state": "idle", "label": "Chờ lệnh", "tool": ""},
    "coordinator": {"state": "idle", "label": "Sẵn sàng", "tool": ""},
}


@dataclass
class UIRunState:
    is_running: bool = False
    just_finished: bool = False
    is_demo: bool = False
    error: Optional[str] = None
    current_cycle: int = 0
    max_cycles: int = 5
    input_folder: Optional[str] = None
    output_dir: str = config.DEFAULT_OUTPUT_DIR
    initial_files: Dict[str, str] = field(default_factory=dict)
    agent_states: Dict[str, Dict[str, Any]] = field(
        default_factory=lambda: {k: dict(v) for k, v in DEFAULT_AGENT_STATES.items()}
    )
    comm_history: List[Dict[str, Any]] = field(default_factory=list)
    latest_comm: Optional[Dict[str, Any]] = None
    tool_calls: Dict[str, List[Dict[str, Any]]] = field(
        default_factory=lambda: {
            "planner": [],
            "coder": [],
            "tester": [],
            "reviewer": [],
            "sandbox": [],
        }
    )
    agent_outputs: Dict[str, List[Dict[str, Any]]] = field(
        default_factory=lambda: {
            "planner": [],
            "coder": [],
            "tester": [],
            "reviewer": [],
            "sandbox": [],
        }
    )
    run_summary: Optional[Dict[str, Any]] = None
    event_queue: queue.Queue = field(default_factory=queue.Queue)
    stop_flag: threading.Event = field(default_factory=threading.Event)

    def reset(
        self,
        max_cycles: int,
        output_dir: str,
        input_folder: Optional[str] = None,
        is_demo: bool = False,
    ) -> None:
        self.is_running = True
        self.just_finished = False
        self.is_demo = is_demo
        self.error = None
        self.current_cycle = 0
        self.max_cycles = max_cycles
        self.input_folder = input_folder
        self.output_dir = os.path.abspath(output_dir or config.DEFAULT_OUTPUT_DIR)
        self.initial_files = {}
        self.agent_states = {k: dict(v) for k, v in DEFAULT_AGENT_STATES.items()}
        self.agent_states["coordinator"] = {"state": "working", "label": "Đang điều phối", "tool": ""}
        self.comm_history = []
        self.latest_comm = None
        self.tool_calls = {
            "planner": [],
            "coder": [],
            "tester": [],
            "reviewer": [],
            "sandbox": [],
        }
        self.agent_outputs = {
            "planner": [],
            "coder": [],
            "tester": [],
            "reviewer": [],
            "sandbox": [],
        }
        self.run_summary = None
        self.stop_flag = threading.Event()
        while not self.event_queue.empty():
            try:
                self.event_queue.get_nowait()
            except queue.Empty:
                break


def drain_events(run_state: UIRunState) -> int:
    """Rút toàn bộ sự kiện từ hàng đợi nền vào trạng thái UI."""
    processed = 0
    while True:
        try:
            ev = run_state.event_queue.get_nowait()
        except queue.Empty:
            break
        processed += 1
        ev_type = ev.get("type")

        if ev_type == "initial_files_loaded":
            run_state.initial_files = ev.get("initial_files", {})
            run_state.input_folder = ev.get("input_folder", run_state.input_folder)
        elif ev_type == "agent_state":
            agent = ev.get("agent")
            if agent in run_state.agent_states:
                prev_tool = run_state.agent_states[agent].get("tool", "")
                new_state = ev.get("state", "idle")
                run_state.agent_states[agent] = {
                    "state": new_state,
                    "label": ev.get("label", ""),
                    "tool": prev_tool if new_state == "working" else "",
                }
        elif ev_type == "agent_tool":
            agent = ev.get("agent")
            tool_name = ev.get("tool", "")
            if agent in run_state.tool_calls:
                run_state.tool_calls[agent].append(ev)
            if agent in run_state.agent_states and ev.get("status") == "running":
                run_state.agent_states[agent]["tool"] = tool_name
                run_state.agent_states[agent]["label"] = f"🔧 {tool_name}"
        elif ev_type == "agent_comm":
            run_state.latest_comm = ev
            run_state.comm_history.append(ev)
        elif ev_type == "agent_output":
            agent = ev.get("agent")
            if agent in run_state.agent_outputs:
                run_state.agent_outputs[agent].append(ev)
        elif ev_type == "cycle_started":
            run_state.current_cycle = ev.get("cycle", run_state.current_cycle)
        elif ev_type == "run_completed":
            run_state.is_running = False
            run_state.just_finished = True
            run_state.run_summary = ev
            success = bool(ev.get("success"))
            for ag, st_info in run_state.agent_states.items():
                if st_info.get("state") == "working":
                    st_info["state"] = "done" if success else "idle"
                    st_info["tool"] = ""
            run_state.agent_states["coordinator"] = {
                "state": "done" if success else "error",
                "label": "Hoàn tất thành công" if success else f"Đạt ngưỡng {ev.get('total_cycles', run_state.max_cycles)}/{run_state.max_cycles} vòng",
                "tool": "",
            }
        elif ev_type == "run_error":
            run_state.is_running = False
            run_state.just_finished = True
            run_state.error = ev.get("error", "Lỗi không xác định")
            for st_info in run_state.agent_states.values():
                if st_info.get("state") == "working":
                    st_info["state"] = "error"
                    st_info["tool"] = ""
            run_state.agent_states["coordinator"] = {
                "state": "error",
                "label": "Gặp lỗi thực thi",
                "tool": "",
            }
    return processed


def start_real_run(
    run_state: UIRunState,
    task_prompt: str,
    enabled_agents: List[str],
    enable_reviewer_tools: bool,
    enable_reviewer_skills: bool,
    input_folder: Optional[str],
    output_dir: str,
    target_language: Optional[str],
    max_cycles: int,
    use_docker: bool,
    enable_shared_memory: bool,
) -> None:
    """Khởi chạy MultiAgentCoordinator thật trong thread nền."""
    run_state.reset(
        max_cycles=max_cycles,
        output_dir=output_dir,
        input_folder=input_folder,
        is_demo=False,
    )
    q = run_state.event_queue

    def _worker() -> None:
        try:
            coordinator = MultiAgentCoordinator(
                output_dir=output_dir,
                max_cycles=max_cycles,
                use_docker=use_docker,
                enable_shared_memory=enable_shared_memory,
                enabled_agents=enabled_agents,
                enable_reviewer_tools=enable_reviewer_tools,
                enable_reviewer_skills=enable_reviewer_skills,
                on_event=q.put,
            )
            asyncio.run(
                coordinator.run(
                    task_prompt=task_prompt,
                    input_folder=input_folder or None,
                    target_language=target_language or None,
                )
            )
        except Exception as exc:
            q.put(
                {
                    "type": "run_error",
                    "timestamp": datetime.datetime.now().strftime("%H:%M:%S"),
                    "error": str(exc),
                }
            )

    t = threading.Thread(target=_worker, daemon=True)
    t.start()


def start_demo_run(run_state: UIRunState, output_dir: str) -> None:
    """Chạy mô phỏng trực quan quá trình các Agent di chuyển, dùng tool, giao tiếp và tự sửa lỗi."""
    demo_dir = os.path.abspath(output_dir or config.DEFAULT_OUTPUT_DIR)
    run_state.reset(max_cycles=3, output_dir=demo_dir, is_demo=True)
    q = run_state.event_queue
    stop_flag = run_state.stop_flag

    def _emit(ev_type: str, **payload: Any) -> None:
        q.put(
            {
                "type": ev_type,
                "timestamp": datetime.datetime.now().strftime("%H:%M:%S"),
                **payload,
            }
        )

    def _sleep(sec: float) -> bool:
        return not stop_flag.wait(sec)

    def _worker() -> None:
        try:
            initial_demo_files = {
                "matrix_ops.py": (
                    "def add_matrix(a, b):\n"
                    "    # TODO: implement matrix addition\n"
                    "    pass\n\n"
                    "def mul_matrix(a, b):\n"
                    "    # TODO: implement matrix multiplication\n"
                    "    pass\n"
                )
            }
            _emit("initial_files_loaded", initial_files=initial_demo_files, input_folder="(Demo Input)")
            _emit("agent_comm", from_agent="coordinator", to_agent="planner", message="Giao bài toán: Hoàn thiện thư viện tính toán ma trận", cycle=0)
            _emit("agent_state", agent="planner", state="working", label="Phân tích GraphRAG...")
            _emit("agent_tool", agent="planner", tool="GraphRAG (AST + Manifest)", args={"folder": "(Demo Input)"}, status="running")
            if not _sleep(1.1):
                return

            _emit(
                "agent_tool",
                agent="planner",
                tool="GraphRAG (AST + Manifest)",
                args={"folder": "(Demo Input)"},
                status="done",
                result_preview="Trích xuất 3 nodes, 1 edge.\n- matrix_ops.py: add_matrix, mul_matrix",
            )

            plan_data = {
                "target_language": "python",
                "architecture_pattern": "Modular Utility Package",
                "execution_order": ["matrix_ops.py", "cli.py"],
                "files": [
                    {
                        "filepath": "matrix_ops.py",
                        "action": "MODIFY",
                        "dependencies": [],
                        "external_dependencies": [],
                        "purpose": "Hoàn thiện các phép toán cộng và nhân ma trận 2D.",
                        "interface_summary": "add_matrix(a, b), mul_matrix(a, b)",
                    },
                    {
                        "filepath": "cli.py",
                        "action": "CREATE",
                        "dependencies": ["matrix_ops.py"],
                        "external_dependencies": [],
                        "purpose": "Hàm điều phối và định dạng kết quả.",
                        "interface_summary": "format_matrix(m) -> str",
                    },
                ],
            }
            _emit("agent_output", agent="planner", cycle=0, title="Kế hoạch kiến trúc ban đầu", plan=plan_data)
            _emit("agent_state", agent="planner", state="done", label="Hoàn tất Plan (PYTHON)")
            _emit("agent_comm", from_agent="planner", to_agent="coder", message="Gửi 2 FileSpec & thứ tự Topo", cycle=0)
            _emit("agent_state", agent="coder", state="working", label="Sinh mã nguồn PYTHON")
            if not _sleep(1.2):
                return

            buggy_files = {
                "matrix_ops.py": (
                    "def add_matrix(a, b):\n"
                    "    return [[a[i][j] + b[i][j] for j in range(len(a[0]))] for i in range(len(a))]\n\n"
                    "def mul_matrix(a, b):\n"
                    "    # Lỗi cố ý ở vòng 1: dùng len(a) thay vì len(b[0])\n"
                    "    return [[sum(a[i][k] * b[k][j] for k in range(len(b))) for j in range(len(a))] for i in range(len(a))]\n"
                ),
                "cli.py": (
                    "from matrix_ops import add_matrix, mul_matrix\n\n"
                    "def format_matrix(m):\n"
                    "    return '\\n'.join(' '.join(map(str, row)) for row in m)\n"
                ),
            }
            _emit("agent_output", agent="coder", cycle=0, title="Mã nguồn ban đầu", files=buggy_files, language="python")
            _emit("agent_state", agent="coder", state="done", label="Đã sinh 2 tệp")
            _emit("agent_comm", from_agent="coder", to_agent="tester", message="Bàn giao 2 tệp mã nguồn", cycle=0)
            _emit("agent_state", agent="tester", state="working", label="Thiết kế Test Harness")
            if not _sleep(1.1):
                return

            test_code = (
                "import unittest\n"
                "from matrix_ops import add_matrix, mul_matrix\n\n"
                "class TestMatrixOps(unittest.TestCase):\n"
                "    def test_rect_mul(self):\n"
                "        a = [[1, 2, 3], [4, 5, 6]]\n"
                "        b = [[7, 8], [9, 10], [11, 12]]\n"
                "        self.assertEqual(mul_matrix(a, b), [[58, 64], [139, 154]])\n\n"
                "if __name__ == '__main__':\n"
                "    unittest.main()\n"
            )
            _emit("agent_output", agent="tester", cycle=0, title="Test Harness ban đầu", test_code=test_code, language="python")
            _emit("agent_state", agent="tester", state="done", label="11 dòng test")

            # Cycle 1
            _emit("cycle_started", cycle=1, max_cycles=3)
            _emit("agent_comm", from_agent="tester", to_agent="sandbox", message="Gửi mã nguồn & test chạy vòng 1", cycle=1)
            _emit("agent_state", agent="sandbox", state="working", label="Thực thi kiểm thử vòng 1")
            if not _sleep(1.1):
                return

            _emit(
                "agent_output",
                agent="sandbox",
                cycle=1,
                title="Kết quả Sandbox Vòng 1",
                status="RUNTIME_ERROR",
                exit_code=1,
                execution_time_ms=48.2,
                stdout="",
                stderr="AssertionError: Lists differ: [[58, 64], [139, 154]] != [[58, 64]]",
            )
            _emit("agent_state", agent="sandbox", state="error", label="RUNTIME_ERROR (48 ms)")
            _emit("agent_comm", from_agent="sandbox", to_agent="reviewer", message="Gửi log lỗi (RUNTIME_ERROR)", cycle=1)
            _emit("agent_state", agent="reviewer", state="working", label="Điều tra lỗi vòng 1")
            _emit("agent_tool", agent="reviewer", tool="search_code", args={"query": "mul_matrix"}, status="running")
            if not _sleep(0.8):
                return

            _emit(
                "agent_tool",
                agent="reviewer",
                tool="search_code",
                args={"query": "mul_matrix"},
                status="done",
                result_preview="matrix_ops.py:4: def mul_matrix(a, b):",
                result_len=38,
            )
            _emit("agent_tool", agent="reviewer", tool="read_file", args={"filepath": "matrix_ops.py"}, status="running")
            if not _sleep(0.8):
                return

            _emit(
                "agent_tool",
                agent="reviewer",
                tool="read_file",
                args={"filepath": "matrix_ops.py"},
                status="done",
                result_preview="def mul_matrix(a, b):\n    return [[sum(...) for j in range(len(a))] ...]",
                result_len=210,
            )

            _emit(
                "agent_output",
                agent="reviewer",
                cycle=1,
                title="Phán quyết Reviewer Vòng 1",
                target="CODER",
                error_category="LOGIC_ERROR",
                root_cause="Hàm mul_matrix trong matrix_ops.py dùng range(len(a)) cho số cột kết quả thay vì range(len(b[0])).",
                instructions="Sửa vòng lặp cột j trong mul_matrix thành range(len(b[0])).",
                failed_files=["matrix_ops.py"],
                auto_fix_note="",
            )
            _emit("agent_state", agent="reviewer", state="done", label="Chỉ định -> CODER")
            _emit("agent_comm", from_agent="reviewer", to_agent="coder", message="Sửa lỗi LOGIC_ERROR trong matrix_ops.py", cycle=1)
            _emit("agent_state", agent="coder", state="working", label="Sửa matrix_ops.py")
            if not _sleep(1.1):
                return

            fixed_files = {
                "matrix_ops.py": (
                    "def add_matrix(a, b):\n"
                    "    return [[a[i][j] + b[i][j] for j in range(len(a[0]))] for i in range(len(a))]\n\n"
                    "def mul_matrix(a, b):\n"
                    "    return [[sum(a[i][k] * b[k][j] for k in range(len(b))) for j in range(len(b[0]))] for i in range(len(a))]\n"
                ),
                "cli.py": buggy_files["cli.py"],
            }
            _emit(
                "agent_output",
                agent="coder",
                cycle=1,
                title="Mã nguồn sau khi sửa (Vòng 1)",
                files=fixed_files,
                fixed_files=["matrix_ops.py"],
                adjustment_logs=["Coder Agent sửa `matrix_ops.py`: ✅ Đã áp dụng các thay đổi mới."],
                language="python",
            )
            _emit("agent_state", agent="coder", state="done", label="Đã sửa 1 tệp")

            # Cycle 2
            _emit("cycle_started", cycle=2, max_cycles=3)
            _emit("agent_comm", from_agent="coder", to_agent="sandbox", message="Gửi mã nguồn đã sửa chạy vòng 2", cycle=2)
            _emit("agent_state", agent="sandbox", state="working", label="Thực thi kiểm thử vòng 2")
            if not _sleep(1.0):
                return

            _emit(
                "agent_output",
                agent="sandbox",
                cycle=2,
                title="Kết quả Sandbox Vòng 2",
                status="SUCCESS",
                exit_code=0,
                execution_time_ms=34.5,
                stdout="Ran 1 test in 0.001s\nOK",
                stderr="",
            )
            _emit("agent_state", agent="sandbox", state="done", label="SUCCESS (35 ms)")

            os.makedirs(demo_dir, exist_ok=True)
            for fname, content in fixed_files.items():
                with open(os.path.join(demo_dir, fname), "w", encoding="utf-8") as f:
                    f.write(content)
            with open(os.path.join(demo_dir, "test_harness.py"), "w", encoding="utf-8") as f:
                f.write(test_code)
            report_md = (
                "# 🚀 BÁO CÁO QUY TRÌNH MULTI-AGENT CODE GENERATION (DEMO)\n\n"
                "- **Ngôn ngữ đích:** `PYTHON`\n"
                "- **Kết quả cuối cùng:** ✅ THÀNH CÔNG (PASS TEST HARNESS)\n"
                "- **Số chu trình tự sửa lỗi:** 2 / 3 vòng\n"
                f"- **Thư mục lưu trữ:** `{demo_dir}`\n"
            )
            report_path = os.path.join(demo_dir, "generation_report.md")
            with open(report_path, "w", encoding="utf-8") as f:
                f.write(report_md)

            _emit(
                "run_completed",
                success=True,
                target_language="python",
                total_cycles=2,
                execution_time_seconds=8.5,
                output_directory=demo_dir,
                report_path=report_path,
            )
        except Exception as exc:
            _emit("run_error", error=str(exc))

    t = threading.Thread(target=_worker, daemon=True)
    t.start()
