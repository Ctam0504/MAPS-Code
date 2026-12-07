"""
run_crosseval.py
================
Kịch bản chạy đánh giá Benchmark CrossCodeEval với Hệ thống Multi-Agent Code Generation.
Vận hành quy trình Multi-Agent (Planner -> Coder -> Tester -> Sandbox Compiler -> Reviewer Self-Correction).

Mục tiêu hệ thống:
  - Coder tạo ra tệp mã nguồn hoàn chỉnh (thay thế vị trí con trỏ bằng logic đầy đủ).
  - Tự động tạo stub cho các module/package/class nội bộ thiếu hụt (Python & Java) để tệp có thể biên dịch độc lập.
  - Nhúng Cross-File Context vào stub tương ứng và tệp tham chiếu comment-only (.py/.java/.h).
  - Tester Agent sinh kịch bản kiểm thử Test Harness.
  - Sandbox thực thi kiểm thử và biên dịch trên Compiler thật.
  - Reviewer Agent thẩm định lỗi và kích hoạt vòng lặp tự sửa lỗi nếu có lỗi.
  - Đánh giá trên Benchmark: Đo lường Exact Match (EM) và Edit Similarity (ES) với Groundtruth.
"""
import io
import tokenize
import shutil
import subprocess
import tempfile
import os
import re
import sys
import json
import time
import ast
import difflib
import tarfile
import asyncio
import argparse
import importlib.util
from typing import Dict, Any, List, Optional, Tuple

# Đảm bảo in tiếng Việt trên console Windows không bị UnicodeEncodeError
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

# Đảm bảo thư mục gốc dự án được nạp vào sys.path
PROJECT_ROOT = os.path.abspath(os.path.dirname(__file__))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from multi_agent_system.coordinator import MultiAgentCoordinator
from multi_agent_system import config

DEFAULT_SYSTEM_MODE = "planner-coder"
SYSTEM_MODES = {
    "coder": {
        "enabled_agents": ["coder"],
        "reviewer_tools": False,
        "reviewer_skills": False,
    },
    "planner-coder": {
        "enabled_agents": ["planner", "coder"],
        "reviewer_tools": False,
        "reviewer_skills": False,
    },
    "planner-coder-tester-reviewer": {
        "enabled_agents": ["planner", "coder", "tester", "reviewer"],
        "reviewer_tools": False,
        "reviewer_skills": False,
    },
    "planner-coder-tester-reviewer-tools": {
        "enabled_agents": ["planner", "coder", "tester", "reviewer"],
        "reviewer_tools": True,
        "reviewer_skills": True,
    },
}

LANGUAGE_CONFIG = {
    "python": {"ext": "py", "marker": "# <COMPLETION_POINT>"},
    "java": {"ext": "java", "marker": "// <COMPLETION_POINT>"},
    "csharp": {"ext": "cs", "marker": "// <COMPLETION_POINT>"},
    "typescript": {"ext": "ts", "marker": "// <COMPLETION_POINT>"},
}

DEFAULT_CROSSEVAL_DIR = os.path.join(
    PROJECT_ROOT, "multi_agent_system", "datasets", "benchmarks_data", "CrossCodeEval"
)
DEFAULT_TAR_PATH = os.path.join(DEFAULT_CROSSEVAL_DIR, "data", "crosscodeeval_data.tar.xz")
DEFAULT_EXTRACTED_DIR = os.path.join(DEFAULT_CROSSEVAL_DIR, "data", "crosscodeeval_data")

# Các package chuẩn trong JDK không được tạo stub (tránh xung đột module trong javac Java 9+)
JAVA_JDK_PACKAGE_PREFIXES = (
    "java.",
    "sun.",
    "com.sun.",
    "jdk.",
    "org.w3c.dom",
    "org.xml.sax",
    "org.ietf.jgss",
    "org.omg.",
    "javax.accessibility.",
    "javax.activity.",
    "javax.crypto.",
    "javax.imageio.",
    "javax.lang.",
    "javax.management.",
    "javax.naming.",
    "javax.net.",
    "javax.print.",
    "javax.rmi.",
    "javax.script.",
    "javax.security.",
    "javax.sound.",
    "javax.sql.",
    "javax.swing.",
    "javax.tools.",
    "javax.transaction.xa.",
    "javax.xml.catalog.",
    "javax.xml.crypto.",
    "javax.xml.datatype.",
    "javax.xml.namespace.",
    "javax.xml.parsers.",
    "javax.xml.stream.",
    "javax.xml.transform.",
    "javax.xml.validation.",
    "javax.xml.xpath.",
)


def _strip_trailing_inline_comment(line: str, language: str = "python") -> str:
    stripped = line.strip()
    if not stripped:
        return ""
    if language == "python":
        if stripped.startswith("#"):
            return stripped
        try:
            tokens = list(tokenize.generate_tokens(io.StringIO(stripped).readline))
            for tok in tokens:
                if tok.type == tokenize.COMMENT:
                    code_part = stripped[:tok.start[1]].strip()
                    return code_part if code_part else stripped
        except Exception:
            pass
    else:
        if stripped.startswith("//"):
            return stripped
        in_str = None
        escaped = False
        i = 0
        while i < len(stripped):
            ch = stripped[i]
            if escaped:
                escaped = False
                i += 1
                continue
            if ch == "\\":
                escaped = True
                i += 1
                continue
            if ch in ('"', "'", "`"):
                if in_str is None:
                    in_str = ch
                elif in_str == ch:
                    in_str = None
            elif in_str is None and stripped[i:i + 2] == "//":
                code_part = stripped[:i].strip()
                return code_part if code_part else stripped
            elif in_str is None and stripped[i:i + 2] == "/*" and "*/" in stripped[i + 2:]:
                end_idx = stripped.find("*/", i + 2)
                if end_idx != -1 and not stripped[end_idx + 2:].strip():
                    code_part = stripped[:i].strip()
                    return code_part if code_part else stripped
            i += 1
    return stripped


def compute_edit_similarity(pred: str, gt: str) -> float:
    """
    Tính Edit Similarity (ES) theo tỷ lệ phần trăm (0.0 đến 100.0).
    Sử dụng fuzzywuzzy nếu có, hoặc difflib.SequenceMatcher tiêu chuẩn.
    """
    p = pred.strip()
    g = gt.strip()
    if not p and not g:
        return 100.0
    if not p or not g:
        return 0.0
    try:
        from fuzzywuzzy import fuzz
        return float(fuzz.ratio(p, g))
    except Exception:
        return round(difflib.SequenceMatcher(None, p, g).ratio() * 100.0, 2)


def _is_known_external_or_stdlib(base_mod: str) -> bool:
    """Kiểm tra module Python có thuộc thư viện chuẩn hoặc đã cài đặt không."""
    if not base_mod:
        return True
    if base_mod in sys.stdlib_module_names:
        return True
    if base_mod in {"unittest", "pytest", "typing", "collections", "itertools", "functools"}:
        return True
    try:
        return importlib.util.find_spec(base_mod) is not None
    except Exception:
        return False


def _collect_imports_from_code(code: str) -> Tuple[Dict[str, set], set]:
    """
    Trích xuất danh sách `from mod import name` và `import mod` từ mã Python.
    Ưu tiên AST, fallback sang Regex nếu mã chưa hoàn chỉnh gây SyntaxError.
    """
    from_imports: Dict[str, set] = {}
    plain_imports: set = set()

    parsed = None
    for candidate in (code, code.replace("# <COMPLETION_POINT>", "")):
        try:
            parsed = ast.parse(candidate)
            break
        except SyntaxError:
            continue

    if parsed is not None:
        for node in ast.walk(parsed):
            if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                base_mod = node.module.split(".")[0]
                names = {a.name for a in node.names if a.name != "*"}
                from_imports.setdefault(base_mod, set()).update(names)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    base_mod = alias.name.split(".")[0]
                    plain_imports.add(base_mod)
        return from_imports, plain_imports

    for line in code.splitlines():
        m_from = re.match(r"^\s*from\s+([a-zA-Z_][a-zA-Z0-9_\.]*)\s+import\s+(.+)$", line)
        if m_from:
            base_mod = m_from.group(1).split(".")[0]
            raw_names = m_from.group(2).split("#")[0]
            names = set()
            for part in raw_names.split(","):
                ident = part.strip().split(" as ")[0].strip()
                if ident and ident != "*" and ident.isidentifier():
                    names.add(ident)
            from_imports.setdefault(base_mod, set()).update(names)
            continue

        m_imp = re.match(r"^\s*import\s+([a-zA-Z_][a-zA-Z0-9_\.,\s]*)", line)
        if m_imp:
            raw_mods = m_imp.group(1).split("#")[0]
            for part in raw_mods.split(","):
                mod = part.strip().split(" as ")[0].strip()
                if mod:
                    plain_imports.add(mod.split(".")[0])

    return from_imports, plain_imports


def parse_crossfile_snippets_by_file(cfc_text: str) -> Dict[str, List[str]]:
    """
    Tách chuỗi crossfile_context thành dict: {ten_file_goc: [cac_doan_snippet]}.
    Hỗ trợ cả marker `# the below code fragment can be found in:` (Python)
    và `// the below code fragment can be found in:` (Java/C#/TS).
    """
    if not cfc_text:
        return {}

    snippets_by_file: Dict[str, List[str]] = {}
    marker_re = re.compile(
        r"(?m)^\s*(?://|#)\s*the below code fragment can be found in:\s*$"
    )
    matches = list(marker_re.finditer(cfc_text))
    if not matches:
        snippets_by_file["general_context"] = [cfc_text.strip()]
        return snippets_by_file

    for idx, match in enumerate(matches):
        start = match.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(cfc_text)
        block = cfc_text[start:end].strip()
        if not block:
            continue
        lines = block.splitlines()
        raw_filename = re.sub(r"^(?://|#)+\s*", "", lines[0].strip()).strip()
        filename = os.path.basename(raw_filename.replace("\\", "/")) or "general_context"
        fragment = "\n".join(lines[1:]).strip()
        if fragment:
            snippets_by_file.setdefault(filename, []).append(fragment)

    return snippets_by_file


def _format_as_comments(text: str, language: str) -> str:
    """Đảm bảo mọi dòng đều được comment hợp lệ theo ngôn ngữ để không gây SyntaxError."""
    comment_prefix = "# " if language == "python" else "// "
    out_lines = []
    for line in text.splitlines():
        stripped = line.lstrip()
        if language == "python":
            out_lines.append(line if stripped.startswith("#") else f"{comment_prefix}{line}")
        else:
            if stripped.startswith("//"):
                clean_line = stripped[2:].lstrip()
            elif stripped.startswith("#"):
                clean_line = stripped.lstrip("#").lstrip()
            else:
                clean_line = line
            if language == "java":
                clean_line = clean_line.replace("\\u", "\\\\u")
            out_lines.append(f"{comment_prefix}{clean_line}")
    return "\n".join(out_lines)


def create_stubs_for_missing_modules(
    code: str,
    workspace_dir: str,
    target_rel_path: str = "",
    snippets_by_file: Optional[Dict[str, List[str]]] = None,
) -> set:
    """
    Tạo stub cho các module Python nội bộ bị thiếu và nhúng cross-file snippets tương ứng.
    Trả về tập tên các file snippet đã được nhúng vào stub.
    """
    attached_files = set()
    snippets_by_file = snippets_by_file or {}

    from_imports, plain_imports = _collect_imports_from_code(code)
    all_mods = set(from_imports.keys()) | plain_imports
    if not all_mods:
        return attached_files

    stub_dirs = [workspace_dir]
    target_full_abs = os.path.abspath(os.path.join(workspace_dir, target_rel_path)) if target_rel_path else ""
    if target_rel_path:
        target_dir = os.path.dirname(target_full_abs)
        if target_dir and os.path.abspath(target_dir) != os.path.abspath(workspace_dir):
            stub_dirs.append(target_dir)

    stub_base_header = (
        "class _StubBase:\n"
        "    def __init__(self, *args, **kwargs): pass\n"
        "    def __call__(self, *args, **kwargs): return self\n"
        "    def __getattr__(self, item): return _StubBase()\n"
        "    def __getitem__(self, item): return _StubBase()\n"
        "    def __setitem__(self, key, value): pass\n"
        "    def __iter__(self): return iter([])\n"
        "    def __len__(self): return 0\n"
        "    def __bool__(self): return False\n"
    )

    target_basename = os.path.splitext(os.path.basename(target_rel_path))[0] if target_rel_path else ""

    for base_mod in sorted(all_mods):
        if base_mod == target_basename or _is_known_external_or_stdlib(base_mod):
            continue

        imported_names = sorted(from_imports.get(base_mod, set()))

        matched_snippets = []
        for fname, frags in snippets_by_file.items():
            if os.path.splitext(fname)[0] == base_mod:
                matched_snippets.extend((fname, frag) for frag in frags)
                attached_files.add(fname)

        for s_dir in stub_dirs:
            stub_path = os.path.join(s_dir, f"{base_mod}.py")
            if target_full_abs and os.path.abspath(stub_path) == target_full_abs:
                continue

            lines = [
                f"# Auto-generated stub for module `{base_mod}` to support compilation\n",
                stub_base_header,
            ]
            for name in imported_names:
                lines.append(f"class {name}(_StubBase):\n    pass\n")
            lines.append("def __getattr__(name):\n    return _StubBase()\n")

            if matched_snippets:
                lines.append(
                    "\n# ==========================================================\n"
                    f"# Cross-File Reference Snippets for `{base_mod}` (Read-only)\n"
                    "# =========================================================="
                )
                for fname, frag in matched_snippets:
                    lines.append(f"# --- Source: {fname} ---")
                    lines.append(_format_as_comments(frag, "python"))

            os.makedirs(s_dir, exist_ok=True)
            with open(stub_path, "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")

    return attached_files


# ==============================================================================
# JAVA STUB GENERATOR (Imports + Cross-File Context + javac Symbol Probe)
# ==============================================================================

def _is_jdk_package(pkg_name: str) -> bool:
    if not pkg_name:
        return False
    pkg_dot = pkg_name if pkg_name.endswith(".") else f"{pkg_name}."
    return pkg_dot.startswith(JAVA_JDK_PACKAGE_PREFIXES)


def _infer_java_source_root(code: str, workspace_dir: str, target_rel_path: str) -> str:
    """Suy ra thư mục gốc Java source (chứa cây package) từ khai báo `package` và đường dẫn tệp."""
    target_full_abs = os.path.abspath(os.path.join(workspace_dir, target_rel_path)) if target_rel_path else ""
    target_dir = os.path.normpath(os.path.dirname(target_full_abs)) if target_full_abs else os.path.abspath(workspace_dir)

    pkg_match = re.search(r"^\s*package\s+([a-zA-Z_][a-zA-Z0-9_\.]*)\s*;", code, re.MULTILINE)
    if pkg_match:
        pkg_rel = pkg_match.group(1).replace(".", os.sep)
        if target_dir.endswith(os.sep + pkg_rel):
            root = target_dir[:-len(pkg_rel)].rstrip(os.sep)
            return root or os.path.abspath(workspace_dir)
        if target_dir == pkg_rel:
            return os.path.abspath(workspace_dir)
        return os.path.join(os.path.abspath(workspace_dir), "_java_stubs")

    return target_dir or os.path.abspath(workspace_dir)


def _java_default_return_expr(ret_type: str) -> str:
    rt = ret_type.strip()
    if rt == "void":
        return ""
    if rt == "boolean":
        return "return false;"
    if rt in ("byte", "short", "int", "long", "char"):
        return "return 0;"
    if rt == "float":
        return "return 0.0f;"
    if rt == "double":
        return "return 0.0;"
    return "return null;"


def _simplify_java_type(raw_type: str) -> str:
    """Chuyển tên kiểu đầy đủ (vd `java.lang.String`) về dạng ngắn gọn hợp lệ."""
    t = raw_type.strip()
    if t.startswith("java.lang.") and "." not in t[len("java.lang."):]:
        return t[len("java.lang."):]
    if t in ("<any>", "<nulltype>", "?"):
        return "Object"
    return t


def _count_java_type_arity(code: str, class_name: str) -> int:
    """Đếm số tham số generic tối đa nếu class được dùng dạng `ClassName<A, B>`."""
    max_arity = 0
    pattern = re.compile(rf"\b{re.escape(class_name)}\s*<")
    for m in pattern.finditer(code):
        idx = m.end()
        depth = 1
        commas = 0
        has_content = False
        while idx < len(code) and depth > 0:
            ch = code[idx]
            if ch == "<":
                depth += 1
            elif ch == ">":
                depth -= 1
            elif ch == "," and depth == 1:
                commas += 1
            elif ch in ";{}()":
                has_content = False
                break
            elif not ch.isspace():
                has_content = True
            idx += 1
        if depth == 0 and has_content:
            max_arity = max(max_arity, commas + 1)
    return max_arity


def _infer_return_type_from_line(line_text: str, method_name: str, code: str) -> str:
    """Suy luận kiểu trả về hợp lý cho method stub dựa trên ngữ cảnh dòng gọi hàm."""
    s = line_text.strip()

    # 1. Gán vào biến có khai báo kiểu tường minh: `Type var = ...methodName(...)`
    m_decl = re.match(
        rf"^(?:final\s+)?([A-Za-z_][A-Za-z0-9_<>\[\]\.\s,?]*?)\s+[a-zA-Z_][a-zA-Z0-9_]*\s*=.*\b{re.escape(method_name)}\s*\(",
        s,
    )
    if m_decl:
        candidate_type = m_decl.group(1).strip()
        if candidate_type and candidate_type not in ("return", "throw", "new", "var"):
            return candidate_type

    # 2. Truyền vào các hàm set/draw quen thuộc
    if re.search(rf"\bsetColor\s*\([^;]*\b{re.escape(method_name)}\s*\(", s):
        return "Color" if re.search(r"\bColor\b", code) else "java.awt.Color"
    if re.search(rf"\bsetFont\s*\([^;]*\b{re.escape(method_name)}\s*\(", s):
        return "Font" if re.search(r"\bFont\b", code) else "java.awt.Font"
    if re.search(rf"\bdrawString\s*\(\s*[^,]*\b{re.escape(method_name)}\s*\(", s):
        return "String"
    if re.search(rf"\bdrawImage\s*\(\s*[^,]*\b{re.escape(method_name)}\s*\(", s):
        return "BufferedImage" if re.search(r"\bBufferedImage\b", code) else "java.awt.Image"

    # 3. Nếu là statement độc lập `...methodName(...);` -> void
    if re.match(rf"^(?:[A-Za-z_][A-Za-z0-9_\.\(\)\s]*\.)?{re.escape(method_name)}\s*\([^;]*\)\s*;\s*$", s):
        return "void"

    # 4. Heuristic theo tên phương thức & biểu thức điều kiện/số học
    lower_m = method_name.lower()
    if method_name.startswith(("is", "has", "can", "should", "contains", "equals")):
        return "boolean"
    if re.search(rf"\b(?:if|while)\s*\(\s*!?\s*[^;]*\b{re.escape(method_name)}\s*\(\s*\)\s*(?:&&|\|\||\))", s):
        return "boolean"
    if any(k in lower_m for k in ("color",)):
        return "Color" if re.search(r"\bColor\b", code) else "java.awt.Color"
    if any(k in lower_m for k in ("font",)):
        return "Font" if re.search(r"\bFont\b", code) else "java.awt.Font"
    if any(k in lower_m for k in ("name", "string", "text", "title", "message", "path", "url")) or method_name == "toString":
        return "String"
    if any(k in lower_m for k in ("width", "height", "size", "count", "length", "index", "angle", "endx", "endy", "getx", "gety", "port")):
        return "int"
    if re.search(rf"\b{re.escape(method_name)}\s*\([^)]*\)\s*[\+\-\*\/<>]", s):
        return "int"

    return "Object"


def _extract_snippet_java_members(snippet_text: str, cls_name: str) -> Dict[str, Any]:
    """Trích xuất nhẹ header/method/field từ snippet CrossCodeEval để làm giàu stub Java."""
    info: Dict[str, Any] = {
        "kind": None,
        "extends": None,
        "methods": {},   # {(name, param_sig): ret_type}
        "fields": {},    # {name: field_type}
    }
    if not snippet_text:
        return info

    m_hdr = re.search(
        rf"\b(?:public|protected|private)?\s*(?:abstract\s+)?(class|interface|enum|@interface)\s+{re.escape(cls_name)}(?:\s*<[^>]+>)?(?:\s+extends\s+([A-Za-z_][A-Za-z0-9_]*))?",
        snippet_text,
    )
    if m_hdr:
        info["kind"] = m_hdr.group(1)
        if m_hdr.group(2):
            info["extends"] = m_hdr.group(2)

    method_re = re.compile(
        r"^\s*(?:public|protected)\s+(static\s+)?([A-Za-z_][A-Za-z0-9_<>\[\]\.]*)\s+([a-zA-Z_][a-zA-Z0-9_]*)\s*\(([^)]*)\)\s*(?:\{|;|throws)",
        re.MULTILINE,
    )
    for m in method_re.finditer(snippet_text):
        is_static = bool(m.group(1))
        ret_type = m.group(2).strip()
        m_name = m.group(3).strip()
        params = m.group(4).strip()
        if m_name == cls_name or ret_type in ("class", "interface", "enum", "return", "new"):
            continue
        info["methods"][(m_name, params, is_static)] = ret_type

    return info


def _write_java_stub_file(stub_spec: Dict[str, Any], target_full_abs: str) -> None:
    stub_path = stub_spec["path"]
    if target_full_abs and os.path.abspath(stub_path) == target_full_abs:
        return

    pkg = stub_spec["pkg"]
    cls_name = stub_spec["cls"]
    kind = stub_spec["kind"]  # "class" | "interface" | "@interface" | "exception"
    extends_cls = stub_spec.get("extends")
    type_params = stub_spec.get("type_params", "")
    imports = stub_spec.get("imports", [])
    methods = stub_spec.get("methods", {})      # {(name, params_str, is_static): ret_type}
    fields = stub_spec.get("fields", {})        # {(name, is_static): f_type}
    matched_snippets = stub_spec.get("snippets", [])

    lines: List[str] = []
    if pkg:
        lines.append(f"package {pkg};")
        lines.append("")

    for imp in sorted(set(imports)):
        # Không import chính package hiện tại hoặc chính lớp này
        if pkg and (imp == f"{pkg}.{cls_name}" or imp == f"{pkg}.*"):
            continue
        lines.append(f"import {imp};")
    if imports:
        lines.append("")

    lines.append(f"// [READ-ONLY AUTO-GENERATED STUB] for `{cls_name}` to support compilation")

    if kind == "@interface":
        lines.append(f"public @interface {cls_name} {{}}")
    elif kind == "interface":
        lines.append(f"public interface {cls_name}{type_params} {{")
        for (m_name, params_str, is_static), ret_type in sorted(methods.items()):
            if is_static:
                body = _java_default_return_expr(ret_type)
                lines.append(f"    static {ret_type} {m_name}({params_str}) {{ {body} }}")
            else:
                lines.append(f"    {ret_type} {m_name}({params_str});")
        lines.append("}")
    else:
        ext_clause = ""
        if kind == "exception":
            ext_clause = f" extends {extends_cls or 'RuntimeException'}"
        elif extends_cls and extends_cls != cls_name:
            ext_clause = f" extends {extends_cls}"

        lines.append(f"public class {cls_name}{type_params}{ext_clause} {{")
        lines.append(f"    public {cls_name}() {{ super(); }}")
        lines.append(f"    public {cls_name}(Object... args) {{ super(); }}")

        for (f_name, is_static), f_type in sorted(fields.items()):
            static_kw = "static " if is_static else ""
            default_val = "0" if f_type in ("int", "long", "short", "byte", "char", "float", "double") else (
                "false" if f_type == "boolean" else "null"
            )
            lines.append(f"    public {static_kw}{f_type} {f_name} = {default_val};")

        for (m_name, params_str, is_static), ret_type in sorted(methods.items()):
            static_kw = "static " if is_static else ""
            body = _java_default_return_expr(ret_type)
            lines.append(f"    public {static_kw}{ret_type} {m_name}({params_str}) {{ {body} }}")
        lines.append("}")

    if matched_snippets:
        lines.append("")
        lines.append("// ==========================================================")
        lines.append(f"// Cross-File Reference Snippets for `{cls_name}` (Read-only)")
        lines.append("// ==========================================================")
        for fname, frag in matched_snippets:
            lines.append(f"// --- Source: {fname} ---")
            lines.append(_format_as_comments(frag, "java"))

    os.makedirs(os.path.dirname(stub_path), exist_ok=True)
    with open(stub_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def _build_probe_candidates(code: str, marker: str) -> List[str]:
    """Tạo các biến thể mã Java hợp lệ cú pháp để `javac` phát hiện các symbol bị thiếu."""
    candidates = []
    # Biến thể 1: xóa marker trực tiếp (tốt cho full-line completion)
    candidates.append(code.replace(marker, ""))

    # Biến thể 2: thay marker bằng null (tốt cho mid-line gán biến)
    candidates.append(code.replace(marker, "null"))

    # Biến thể 3: comment dòng chứa marker (tốt cho mid-line lời gọi hàm chưa đóng ngoặc như `g.setColor(`)
    lines = code.splitlines()
    commented_lines = []
    for ln in lines:
        if marker in ln:
            commented_lines.append("// [PROBE_SKIPPED] " + ln.replace(marker, ""))
        else:
            commented_lines.append(ln)
    candidates.append("\n".join(commented_lines))
    return candidates


def create_java_stubs_for_sample(
    code: str,
    workspace_dir: str,
    target_rel_path: str = "",
    snippets_by_file: Optional[Dict[str, List[str]]] = None,
) -> set:
    """
    Tạo stub `.java` cho cả:
      1) Các `import` ngoài JDK bị thiếu.
      2) Các lớp cùng package & phương thức/thuộc tính bị thiếu (phát hiện qua `javac` symbol probe + cross-file context).
    Nhúng cross-file snippets khớp tên file vào stub tương ứng.
    """
    attached_files = set()
    snippets_by_file = snippets_by_file or {}

    pkg_match = re.search(r"^\s*package\s+([a-zA-Z_][a-zA-Z0-9_\.]*)\s*;", code, re.MULTILINE)
    current_pkg = pkg_match.group(1) if pkg_match else ""
    target_class_name = os.path.splitext(os.path.basename(target_rel_path))[0] if target_rel_path else ""
    target_full_abs = os.path.abspath(os.path.join(workspace_dir, target_rel_path)) if target_rel_path else ""
    source_root = _infer_java_source_root(code, workspace_dir, target_rel_path)

    # Lấy các import chuẩn (java.*, javax.*, ...) từ file đích để dùng lại trong các file stub
    reusable_imports: List[str] = []
    imported_class_pkg: Dict[str, str] = {}  # {SimpleName: pkg}
    import_matches = re.findall(
        r"^\s*import\s+(static\s+)?([a-zA-Z_][a-zA-Z0-9_\.\*]*)\s*;",
        code,
        re.MULTILINE,
    )
    for is_static, imp_path in import_matches:
        if not is_static:
            parts = imp_path.split(".")
            if len(parts) >= 2 and parts[-1] != "*":
                imported_class_pkg[parts[-1]] = ".".join(parts[:-1])
            if _is_jdk_package(".".join(parts[:-1]) if parts[-1] == "*" else ".".join(parts[:-1])):
                reusable_imports.append(imp_path)

    # Nếu code chưa có `java.awt.Color` / `java.awt.Font` / `java.awt.image.BufferedImage` mà có dùng thì bổ sung import cho stub
    for std_imp in ("java.awt.Color", "java.awt.Font", "java.awt.image.BufferedImage"):
        if std_imp not in reusable_imports and re.search(rf"\b{std_imp.split('.')[-1]}\b", code):
            reusable_imports.append(std_imp)

    stubs: Dict[Tuple[str, str], Dict[str, Any]] = {}  # {(pkg, cls): stub_spec}
    wildcard_pkgs: set = set()

    def ensure_stub(pkg_name: str, cls_name: str) -> Optional[Dict[str, Any]]:
        if not cls_name or not cls_name[0].isalpha():
            return None
        if pkg_name == current_pkg and cls_name == target_class_name:
            return None
        if _is_jdk_package(pkg_name):
            return None

        key = (pkg_name, cls_name)
        if key in stubs:
            return stubs[key]

        matched_snippets = []
        for fname, frags in snippets_by_file.items():
            if os.path.splitext(fname)[0] == cls_name:
                matched_snippets.extend((fname, frag) for frag in frags)
                attached_files.add(fname)

        snippet_joined = "\n".join(frag for _, frag in matched_snippets)
        snip_info = _extract_snippet_java_members(snippet_joined, cls_name)

        is_annotation = bool(
            re.search(rf"@{re.escape(cls_name)}\b", code)
            or snip_info["kind"] == "@interface"
        )
        is_interface = (not is_annotation) and bool(
            re.search(rf"\bimplements\b[^{{]*\b{re.escape(cls_name)}\b", code)
            or snip_info["kind"] == "interface"
        )
        is_exception = (not is_annotation and not is_interface) and bool(
            cls_name.endswith(("Exception", "Error", "Throwable"))
            or re.search(rf"\b(?:throws|catch\s*\([^)]*)\s+{re.escape(cls_name)}\b", code)
        )

        kind = (
            "@interface" if is_annotation
            else ("interface" if is_interface else ("exception" if is_exception else "class"))
        )

        arity = _count_java_type_arity(code, cls_name)
        type_params = ""
        if arity > 0 and kind not in ("@interface", "exception"):
            type_params = "<" + ", ".join(f"T{i}" for i in range(arity)) + ">"

        pkg_dir = os.path.join(source_root, *pkg_name.split(".")) if pkg_name else source_root
        stub_path = os.path.join(pkg_dir, f"{cls_name}.java")

        spec = {
            "pkg": pkg_name,
            "cls": cls_name,
            "path": stub_path,
            "kind": kind,
            "extends": snip_info.get("extends"),
            "type_params": type_params,
            "imports": list(reusable_imports),
            "methods": dict(snip_info.get("methods", {})),
            "fields": {},
            "snippets": matched_snippets,
        }
        stubs[key] = spec
        return spec

    # Bước 1: Tạo stub từ các câu lệnh `import` ngoài JDK
    for is_static, imp_path in import_matches:
        parts = imp_path.split(".")
        if len(parts) < 2:
            continue
        if is_static:
            if len(parts) < 3:
                continue
            pkg_name = ".".join(parts[:-2])
            cls_name = parts[-2]
            member_name = parts[-1]
            spec = ensure_stub(pkg_name, cls_name)
            if spec and member_name != "*":
                if re.search(rf"\b{re.escape(member_name)}\s*\(", code):
                    spec["methods"].setdefault((member_name, "Object... args", True), "Object")
                else:
                    spec["fields"].setdefault((member_name, True), "Object")
        else:
            if parts[-1] == "*":
                pkg_name = ".".join(parts[:-1])
                if not _is_jdk_package(pkg_name):
                    wildcard_pkgs.add(pkg_name)
            else:
                pkg_name = ".".join(parts[:-1])
                cls_name = parts[-1]
                ensure_stub(pkg_name, cls_name)

    for pkg_name in sorted(wildcard_pkgs):
        pkg_dir = os.path.join(source_root, *pkg_name.split("."))
        marker_path = os.path.join(pkg_dir, "_StubPackageMarker.java")
        if target_full_abs and os.path.abspath(marker_path) == target_full_abs:
            continue
        if not os.path.exists(marker_path):
            os.makedirs(pkg_dir, exist_ok=True)
            with open(marker_path, "w", encoding="utf-8") as f:
                f.write(
                    f"package {pkg_name};\n\n"
                    f"// [READ-ONLY AUTO-GENERATED STUB] package marker for `import {pkg_name}.*;`\n"
                    f"public class _StubPackageMarker {{}}\n"
                )

    for spec in stubs.values():
        _write_java_stub_file(spec, target_full_abs)

    # Bước 2: Dùng `javac` probe để tự phát hiện lớp cùng package & method/field/extends bị thiếu
    if not shutil.which("javac") or not target_rel_path:
        return attached_files

    marker = LANGUAGE_CONFIG["java"]["marker"]
    probe_candidates = _build_probe_candidates(code, marker)

    with tempfile.TemporaryDirectory() as tmp_root:
        probe_file = os.path.join(tmp_root, target_rel_path)
        os.makedirs(os.path.dirname(probe_file), exist_ok=True)
        probe_out = os.path.join(tmp_root, "_classes")
        os.makedirs(probe_out, exist_ok=True)

        # Chọn biến thể probe ít lỗi cú pháp nhất (ưu tiên biến thể cho ra lỗi symbol)
        best_probe_code = probe_candidates[0]
        for cand in probe_candidates:
            with open(probe_file, "w", encoding="utf-8") as pf:
                pf.write(cand)
            proc = subprocess.run(
                [
                    "javac", "-encoding", "UTF-8", "-proc:none", "-Xlint:none",
                    "-sourcepath", os.pathsep.join([source_root, os.path.dirname(probe_file), workspace_dir]),
                    "-d", probe_out, probe_file,
                ],
                cwd=workspace_dir,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=20,
            )
            err_txt = (proc.stderr or proc.stdout or "")
            if "cannot find symbol" in err_txt or proc.returncode == 0:
                best_probe_code = cand
                break

        with open(probe_file, "w", encoding="utf-8") as pf:
            pf.write(best_probe_code)
        probe_lines = best_probe_code.splitlines()

        def find_stub_by_name(cls_name: str) -> Optional[Dict[str, Any]]:
            # Ưu tiên lớp trong current_pkg hoặc đã import
            if (current_pkg, cls_name) in stubs:
                return stubs[(current_pkg, cls_name)]
            if cls_name in imported_class_pkg:
                k = (imported_class_pkg[cls_name], cls_name)
                if k in stubs:
                    return stubs[k]
            for (p, c), sp in stubs.items():
                if c == cls_name:
                    return sp
            return None

        # Vòng lặp tối đa 5 lượt giải quyết triệt để class -> method/field -> extends/return-type
        for _ in range(5):
            proc = subprocess.run(
                [
                    "javac", "-encoding", "UTF-8", "-proc:none", "-Xlint:none",
                    "-Xmaxerrs", "200",
                    "-sourcepath", os.pathsep.join([source_root, os.path.dirname(probe_file), workspace_dir]),
                    "-d", probe_out, probe_file,
                ],
                cwd=workspace_dir,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=20,
            )
            if proc.returncode == 0:
                break

            output = (proc.stderr or proc.stdout or "")
            changed = False
            out_lines = output.splitlines()
            i = 0
            while i < len(out_lines):
                line = out_lines[i]
                m_err = re.search(r":(\d+):\s*error:\s*(.+)$", line)
                if not m_err:
                    i += 1
                    continue

                err_lineno = int(m_err.group(1))
                err_msg = m_err.group(2).strip()
                src_line = probe_lines[err_lineno - 1] if 1 <= err_lineno <= len(probe_lines) else ""

                if err_msg == "cannot find symbol":
                    sym_line = ""
                    loc_line = ""
                    for j in range(i + 1, min(i + 6, len(out_lines))):
                        s_l = out_lines[j].strip()
                        if s_l.startswith("symbol:"):
                            sym_line = s_l[len("symbol:"):].strip()
                        elif s_l.startswith("location:"):
                            loc_line = s_l[len("location:"):].strip()
                            break

                    # 1) Thiếu class
                    m_cls = re.match(r"class\s+([A-Za-z_][A-Za-z0-9_]*)$", sym_line)
                    if m_cls:
                        missing_cls = m_cls.group(1)
                        pkg_for_cls = imported_class_pkg.get(missing_cls, current_pkg)
                        m_loc_pkg = re.match(r"package\s+([A-Za-z_][A-Za-z0-9_\.]*)$", loc_line)
                        if m_loc_pkg:
                            pkg_for_cls = m_loc_pkg.group(1)
                        if (pkg_for_cls, missing_cls) not in stubs:
                            if ensure_stub(pkg_for_cls, missing_cls):
                                changed = True

                    # 2) Thiếu method
                    m_meth = re.match(r"method\s+([A-Za-z_][A-Za-z0-9_]*)\(([^)]*)\)$", sym_line)
                    if m_meth:
                        meth_name = m_meth.group(1)
                        raw_args = m_meth.group(2).strip()
                        target_cls = None
                        m_loc_cls = re.search(r"(?:class|interface)\s+([A-Za-z_][A-Za-z0-9_\.]*)$", loc_line)
                        if m_loc_cls:
                            target_cls = m_loc_cls.group(1).split(".")[-1]
                        if target_cls:
                            sp = find_stub_by_name(target_cls)
                            if sp is not None:
                                if not raw_args:
                                    params_str = ""
                                elif "<any>" in raw_args or "<nulltype>" in raw_args:
                                    params_str = "Object... args"
                                else:
                                    arg_parts = [_simplify_java_type(a) for a in raw_args.split(",")]
                                    params_str = ", ".join(f"{tp} p{idx}" for idx, tp in enumerate(arg_parts))

                                ret_type = _infer_return_type_from_line(src_line, meth_name, code)
                                m_key = (meth_name, params_str, False)
                                # Tránh trùng lặp nếu đã có chữ ký tương ứng
                                if m_key not in sp["methods"] and (meth_name, "Object... args", False) not in sp["methods"]:
                                    sp["methods"][m_key] = ret_type
                                    changed = True

                    # 3) Thiếu field / variable
                    m_var = re.match(r"variable\s+([A-Za-z_][A-Za-z0-9_]*)$", sym_line)
                    if m_var:
                        var_name = m_var.group(1)
                        m_loc_cls = re.search(r"(?:class|interface)\s+([A-Za-z_][A-Za-z0-9_\.]*)$", loc_line)
                        if m_loc_cls:
                            target_cls = m_loc_cls.group(1).split(".")[-1]
                            sp = find_stub_by_name(target_cls)
                            if sp is not None:
                                f_key = (var_name, True)
                                if f_key not in sp["fields"]:
                                    sp["fields"][f_key] = "Object"
                                    changed = True

                elif err_msg.startswith("incompatible types:"):
                    # Xử lý ép kiểu `(Sub) superObj` hoặc `instanceof` khi Sub cần kế thừa Super
                    m_incompat = re.match(
                        r"incompatible types:\s+([A-Za-z_][A-Za-z0-9_\.]*)\s+cannot be converted to\s+([A-Za-z_][A-Za-z0-9_\.]*)",
                        err_msg,
                    )
                    if m_incompat:
                        src_t = m_incompat.group(1).split(".")[-1]
                        dst_t = m_incompat.group(2).split(".")[-1]
                        sp_src = find_stub_by_name(src_t)
                        sp_dst = find_stub_by_name(dst_t)

                        # Trường hợp 1: `(Sub) superObj` -> Sub extends Super
                        if sp_src is not None and sp_dst is not None and sp_dst["kind"] == "class" and not sp_dst.get("extends"):
                            if sp_src["kind"] == "class":
                                sp_dst["extends"] = src_t
                                changed = True
                        # Trường hợp 2: method trên stub trả về Object nhưng chỗ gọi cần dst_t (vd int, Color, String...)
                        elif src_t == "Object":
                            m_call = re.findall(r"\.([a-zA-Z_][a-zA-Z0-9_]*)\s*\(", src_line)
                            for m_name in m_call:
                                for sp in stubs.values():
                                    for mk, rv in list(sp["methods"].items()):
                                        if mk[0] == m_name and rv == "Object":
                                            sp["methods"][mk] = dst_t
                                            changed = True

                elif err_msg.startswith("package ") and err_msg.endswith(" does not exist"):
                    m_pkg = re.match(r"package\s+([A-Za-z_][A-Za-z0-9_\.]*)\s+does not exist", err_msg)
                    if m_pkg:
                        pkg_name = m_pkg.group(1)
                        if not _is_jdk_package(pkg_name) and pkg_name not in wildcard_pkgs:
                            wildcard_pkgs.add(pkg_name)
                            pkg_dir = os.path.join(source_root, *pkg_name.split("."))
                            marker_path = os.path.join(pkg_dir, "_StubPackageMarker.java")
                            os.makedirs(pkg_dir, exist_ok=True)
                            with open(marker_path, "w", encoding="utf-8") as mf:
                                mf.write(f"package {pkg_name};\npublic class _StubPackageMarker {{}}\n")
                            changed = True

                i += 1

            # Kiểm tra thêm quan hệ ép kiểu `((Sub) var)` khi `var` có kiểu stub `Super`
            for sp_sub in list(stubs.values()):
                if sp_sub["kind"] != "class" or sp_sub.get("extends"):
                    continue
                cls_sub = sp_sub["cls"]
                for m_cast in re.finditer(rf"\(\s*{re.escape(cls_sub)}\s*\)\s*([a-zA-Z_][a-zA-Z0-9_]*)", code):
                    var_name = m_cast.group(1)
                    m_var_decl = re.search(rf"\b([A-Z][A-Za-z0-9_]*)\s+{re.escape(var_name)}\b", code)
                    if m_var_decl:
                        super_name = m_var_decl.group(1)
                        sp_super = find_stub_by_name(super_name)
                        if sp_super is not None and sp_super["kind"] == "class" and super_name != cls_sub:
                            sp_sub["extends"] = super_name
                            changed = True
                            break

            if not changed:
                break

            for sp in stubs.values():
                _write_java_stub_file(sp, target_full_abs)

    return attached_files


def write_remaining_crossfile_context_file(
    snippets_by_file: Dict[str, List[str]],
    attached_files: set,
    workspace_dir: str,
    language: str,
    target_rel_path: str = "",
):
    """
    Ghi các cross-file snippets chưa được ghép vào stub thành file code comment-only
    (.py, .java, hoặc .h) để hệ thống chỉ đọc file code vẫn đọc được đầy đủ.
    """
    remaining = {k: v for k, v in snippets_by_file.items() if k not in attached_files}
    if not remaining:
        return

    ext_map = {
        "python": "py",
        "java": "java",
        "csharp": "h",
        "typescript": "h",
        "c": "h",
    }
    ref_ext = ext_map.get(language, "py")
    ref_filename = f"crossfile_context_ref.{ref_ext}"
    if os.path.basename(target_rel_path) == ref_filename:
        ref_filename = f"_crossfile_context_ref.{ref_ext}"

    ref_path = os.path.join(workspace_dir, ref_filename)

    sections = []
    header = (
        "Cross-File Reference Snippets from other files in the repository (Read-only).\n"
        "Use this ONLY to understand APIs/signatures. Do NOT copy internal variable names blindly."
    )
    sections.append(_format_as_comments(header, language))

    for fname, frags in remaining.items():
        sections.append(_format_as_comments(f"\n=== File: {fname} ===", language))
        for frag in frags:
            sections.append(_format_as_comments(frag, language))

    content = "\n\n".join(sections) + "\n"
    if ref_ext == "h":
        content = f"#ifndef CROSSFILE_CONTEXT_REF_H\n#define CROSSFILE_CONTEXT_REF_H\n\n{content}\n#endif\n"

    with open(ref_path, "w", encoding="utf-8") as f:
        f.write(content)


def prepare_sample_workspace(sample: Dict[str, Any], workspace_dir: str, language: str) -> Tuple[str, str]:
    """
    Chuẩn bị workspace sạch và tự chứa (Self-contained) để Compiler thật có thể biên dịch:
    - Ghi tệp đích cần hoàn thiện với marker <COMPLETION_POINT> đúng tại vị trí con trỏ.
    - Tạo stub cho các module/package/class nội bộ bị thiếu + ghép snippet trùng tên vào stub.
    - Ghi các snippet còn lại vào tệp code comment-only (`crossfile_context_ref.{py,java,h}`).
    """
    os.makedirs(workspace_dir, exist_ok=True)
    lang_cfg = LANGUAGE_CONFIG.get(language, {"ext": "py", "marker": "# <COMPLETION_POINT>"})
    ext = lang_cfg["ext"]
    marker = lang_cfg["marker"]

    metadata = sample.get("metadata", {})
    target_rel_path = metadata.get("file", f"target_module.{ext}").lstrip("/\\")

    old_md_path = os.path.join(workspace_dir, "reference_crossfile_context.md")
    if os.path.exists(old_md_path):
        os.remove(old_md_path)

    cfc = sample.get("crossfile_context", {})
    cfc_text = ""
    if isinstance(cfc, dict):
        cfc_text = cfc.get("text", "")
    elif isinstance(cfc, str):
        cfc_text = cfc

    prompt_raw = sample.get("prompt", "")
    right_raw = sample.get("right_context", "")
    target_full_path = os.path.join(workspace_dir, target_rel_path)
    os.makedirs(os.path.dirname(target_full_path), exist_ok=True)

    sep_after = "" if right_raw.startswith(("\n", "\r\n")) or not right_raw else "\n"
    initial_target_content = f"{prompt_raw}{marker}{sep_after}{right_raw}"
    with open(target_full_path, "w", encoding="utf-8") as f:
        f.write(initial_target_content)

    snippets_by_file = parse_crossfile_snippets_by_file(cfc_text)
    attached_files = set()

    if language == "python":
        attached_files = create_stubs_for_missing_modules(
            initial_target_content, workspace_dir, target_rel_path, snippets_by_file
        )
    elif language == "java":
        attached_files = create_java_stubs_for_sample(
            initial_target_content, workspace_dir, target_rel_path, snippets_by_file
        )

    write_remaining_crossfile_context_file(
        snippets_by_file, attached_files, workspace_dir, language, target_rel_path
    )

    return target_rel_path, cfc_text


def _strip_markdown_fences(text: str) -> str:
    cleaned = text.replace("\r\n", "\n")
    stripped = cleaned.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if len(lines) >= 2 and lines[-1].strip() == "```":
            return "\n".join(lines[1:-1])
        if len(lines) >= 1:
            return "\n".join(lines[1:])
    return cleaned


def _strip_same_line_right_suffix(candidate: str, right_first_line: str) -> str:
    """Cắt bỏ phần đầu dòng của right_context nếu nó nằm cùng dòng với completion."""
    if not candidate or not right_first_line:
        return candidate
    if candidate.endswith(right_first_line):
        return candidate[:-len(right_first_line)].strip()
    return candidate


def extract_prediction_from_generated(
    full_content: str,
    prompt_raw: str,
    right_raw: str,
    marker: str = "# <COMPLETION_POINT>"
) -> str:
    """
    Trích xuất chính xác đoạn mã do Agent điền vào vị trí con trỏ (completion point),
    hỗ trợ cả trường hợp completion bắt đầu từ giữa dòng (mid-line completion)
    và trường hợp right_context bắt đầu ngay trên cùng dòng.
    """
    if not full_content:
        return ""

    cleaned = _strip_markdown_fences(full_content)
    prompt_norm = (prompt_raw or "").replace("\r\n", "\n")
    right_norm = (right_raw or "").replace("\r\n", "\n")

    right_first_line = ""
    if right_norm and not right_norm.startswith("\n"):
        right_first_line = right_norm.split("\n", 1)[0].strip()

    # 1. Khớp trực tiếp prefix gốc (không strip) -> chính xác nhất
    if prompt_norm and cleaned.startswith(prompt_norm):
        rem = cleaned[len(prompt_norm):]
        rem_first_line = rem.split("\n", 1)[0]
        if marker in rem_first_line:
            rem_line = rem_first_line.replace(marker, "").strip()
            return _strip_same_line_right_suffix(rem_line, right_first_line)
        if right_norm and rem.endswith(right_norm):
            extracted = rem[:-len(right_norm)].strip()
            return extracted.splitlines()[0].strip() if extracted else ""
        if right_norm.strip() and rem.rstrip().endswith(right_norm.rstrip()):
            extracted = rem.rstrip()[:-len(right_norm.rstrip())].strip()
            return extracted.splitlines()[0].strip() if extracted else ""
        first_line = rem_first_line.strip()
        if first_line:
            return _strip_same_line_right_suffix(first_line, right_first_line)

    cleaned_lines = cleaned.split("\n")
    prompt_lines = prompt_norm.split("\n") if prompt_norm else [""]

    is_midline = bool(prompt_norm) and not prompt_norm.endswith("\n") and bool(prompt_lines[-1].strip())
    midline_prefix = prompt_lines[-1].lstrip() if is_midline else ""

    # 2. Nếu Agent vẫn giữ nguyên dòng chứa marker
    for idx, line in enumerate(cleaned_lines):
        if marker in line:
            before_marker, after_marker = line.split(marker, 1)
            if is_midline and before_marker.lstrip().startswith(midline_prefix):
                part = before_marker.lstrip()[len(midline_prefix):].strip()
                if not part and after_marker.strip():
                    part = after_marker.strip()
                return _strip_same_line_right_suffix(part, right_first_line)
            if before_marker.strip():
                return _strip_same_line_right_suffix(before_marker.strip(), right_first_line)
            if after_marker.strip():
                return _strip_same_line_right_suffix(after_marker.strip(), right_first_line)
            if idx + 1 < len(cleaned_lines):
                return _strip_same_line_right_suffix(cleaned_lines[idx + 1].strip(), right_first_line)

    # 3. Căn chỉnh context theo dòng để định vị dòng completion
    prefix_context = prompt_lines[:-1] if is_midline else (
        prompt_lines[:-1] if prompt_norm.endswith("\n") else prompt_lines
    )
    anchor_lines = [l.strip() for l in prefix_context if l.strip()][-15:]
    cleaned_stripped = [l.strip() for l in cleaned_lines]

    search_start = 0
    if anchor_lines:
        matcher = difflib.SequenceMatcher(None, anchor_lines, cleaned_stripped)
        non_empty_blocks = [b for b in matcher.get_matching_blocks() if b.size > 0]
        if non_empty_blocks:
            last_block = non_empty_blocks[-1]
            largest_block = max(non_empty_blocks, key=lambda b: b.size)
            chosen = last_block if (last_block.size >= 2 or largest_block.size < 2) else largest_block
            search_start = chosen.b + chosen.size

            a_idx = chosen.a + chosen.size
            while a_idx < len(anchor_lines) and search_start < len(cleaned_stripped):
                while search_start < len(cleaned_stripped) and not cleaned_stripped[search_start]:
                    search_start += 1
                if search_start >= len(cleaned_stripped):
                    break
                sim = difflib.SequenceMatcher(None, anchor_lines[a_idx], cleaned_stripped[search_start]).ratio()
                if sim >= 0.6:
                    a_idx += 1
                    search_start += 1
                else:
                    break

    suffix_lines = [l.strip() for l in right_norm.lstrip("\n").split("\n") if l.strip()][:15]
    search_end = len(cleaned_lines)
    if suffix_lines and search_start < len(cleaned_stripped):
        matcher_r = difflib.SequenceMatcher(None, suffix_lines, cleaned_stripped[search_start:])
        best_r = max(matcher_r.get_matching_blocks(), key=lambda b: b.size, default=None)
        if best_r and best_r.size > 0:
            search_end = search_start + best_r.b

    if is_midline:
        prefixes_to_try = [midline_prefix]
        if midline_prefix.rstrip() != midline_prefix:
            prefixes_to_try.append(midline_prefix.rstrip())

        for mp in prefixes_to_try:
            for i in range(search_start, len(cleaned_lines)):
                ls = cleaned_lines[i].lstrip()
                if ls.startswith(mp):
                    cand = ls[len(mp):].strip()
                    return _strip_same_line_right_suffix(cand, right_first_line)
            for line in cleaned_lines:
                ls = line.lstrip()
                if ls.startswith(mp):
                    cand = ls[len(mp):].strip()
                    return _strip_same_line_right_suffix(cand, right_first_line)

    for i in range(search_start, min(search_end, len(cleaned_lines))):
        candidate = cleaned_lines[i].strip()
        if candidate and marker not in candidate:
            return _strip_same_line_right_suffix(candidate, right_first_line)

    p_set = {l.strip() for l in prompt_lines if l.strip()}
    for line in cleaned_lines[search_start:]:
        ls = line.strip()
        if ls and ls not in p_set and marker not in ls:
            return _strip_same_line_right_suffix(ls, right_first_line)

    return ""


def parse_arguments():
    parser = argparse.ArgumentParser(
        description="Chạy Benchmark CrossCodeEval với Hệ thống Multi-Agent Code Generation trên Compiler thật"
    )
    parser.add_argument(
        "--mode",
        choices=list(SYSTEM_MODES.keys()),
        default=DEFAULT_SYSTEM_MODE,
        help=f"Chế độ tác tử (mặc định: {DEFAULT_SYSTEM_MODE})"
    )
    parser.add_argument(
        "--language", "-l",
        choices=["python", "java", "csharp", "typescript"],
        default="java",
        help="Ngôn ngữ benchmark cần đánh giá (mặc định: java)"
    )
    parser.add_argument(
        "--retriever",
        choices=["bm25", "unixcoder_cosine_sim", "openai_cosine_sim", "baseline"],
        default="bm25",
        help="Phương pháp retriever ngữ cảnh xuyên tệp (mặc định: bm25)"
    )
    parser.add_argument(
        "--setting",
        choices=["rg1", "oracle"],
        default="rg1",
        help="Cấu hình retrieval: rg1 (top-k retrieval) hoặc oracle (mặc định: rg1)"
    )
    parser.add_argument(
        "--cycles", "-c",
        type=int,
        default=config.MAX_SELF_CORRECTION_CYCLES,
        help=f"Số vòng lặp tự sửa lỗi tối đa (mặc định: {config.MAX_SELF_CORRECTION_CYCLES})"
    )
    parser.add_argument(
        "--docker",
        action="store_true",
        default=config.SANDBOX_USE_DOCKER,
        help="Kích hoạt Sandbox bằng Docker Container thay vì Local Subprocess"
    )
    parser.add_argument(
        "--share-mem",
        action=argparse.BooleanOptionalAction,
        default=config.ENABLE_SHARED_MEMORY,
        help="Bật/Tắt tính năng chia sẻ bộ nhớ (Shared Memory) giữa các Agent"
    )
    parser.add_argument(
        "--output-dir", "-o",
        type=str,
        default=os.path.join(PROJECT_ROOT, "benchmark_output", "CrossCodeEval"),
        help="Thư mục lưu kết quả và workspace sinh mã"
    )
    parser.add_argument(
        "--limit", "-n",
        type=int,
        default=0,
        help="Số lượng mẫu benchmark cần chạy (0 hoặc số âm: chạy toàn bộ, mặc định: 0)"
    )
    parser.add_argument(
        "--start-idx",
        type=int,
        default=0,
        help="Vị trí bắt đầu duyệt mẫu trong dataset (mặc định: 0)"
    )
    parser.add_argument(
        "--task-id",
        type=str,
        default=None,
        help="Chỉ định chạy chính xác một task_id cụ thể (bỏ qua các mẫu khác)"
    )
    parser.add_argument(
        "--dataset-file",
        type=str,
        default=None,
        help="Đường dẫn trực tiếp tới tệp jsonl dữ liệu của CrossCodeEval (tùy chọn)"
    )
    parser.add_argument(
        "--save-results",
        type=str,
        default=None,
        help="Đường dẫn tệp jsonl lưu kết quả đánh giá (mặc định: <output-dir>/results_crosseval.jsonl)"
    )
    parser.add_argument(
        "--keep-workspace",
        action="store_true",
        default=False,
        help="Giữ lại thư mục workspace sau khi chạy xong từng task (mặc định: xóa để tiết kiệm dung lượng)"
    )
    return parser.parse_args()


def get_dataset_lines(args) -> List[Dict[str, Any]]:
    if args.dataset_file and os.path.exists(args.dataset_file):
        print(f"📖 Đang đọc dữ liệu từ tệp chỉ định: {args.dataset_file}")
        with open(args.dataset_file, "r", encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]

    if args.retriever == "baseline":
        target_filename = "line_completion.jsonl"
    else:
        target_filename = f"line_completion_{args.setting}_{args.retriever}.jsonl"

    extracted_path = os.path.join(DEFAULT_EXTRACTED_DIR, args.language, target_filename)
    if os.path.exists(extracted_path):
        print(f"📖 Đang đọc dữ liệu từ thư mục đã giải nén: {extracted_path}")
        with open(extracted_path, "r", encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]

    tar_member_path = f"{args.language}/{target_filename}"
    if os.path.exists(DEFAULT_TAR_PATH):
        print(f"📦 Đang trích xuất '{tar_member_path}' từ '{DEFAULT_TAR_PATH}'...")
        os.makedirs(os.path.dirname(extracted_path), exist_ok=True)
        with tarfile.open(DEFAULT_TAR_PATH, "r:xz") as tar:
            try:
                member = tar.getmember(tar_member_path)
                f_extract = tar.extractfile(member)
                if f_extract:
                    content = f_extract.read().decode("utf-8")
                    with open(extracted_path, "w", encoding="utf-8") as out_f:
                        out_f.write(content)
                    print(f"✅ Đã lưu bộ nhớ đệm tại: {extracted_path}")
                    return [json.loads(line) for line in content.splitlines() if line.strip()]
            except KeyError:
                print(f"⚠️ Không tìm thấy '{tar_member_path}'. Thử file mặc định 'line_completion.jsonl'...")
                fallback_member = f"{args.language}/line_completion.jsonl"
                member = tar.getmember(fallback_member)
                f_extract = tar.extractfile(member)
                if f_extract:
                    content = f_extract.read().decode("utf-8")
                    return [json.loads(line) for line in content.splitlines() if line.strip()]

    raise FileNotFoundError(
        f"Không tìm thấy dữ liệu CrossCodeEval tại '{extracted_path}' hoặc '{DEFAULT_TAR_PATH}'."
    )


def extract_sandbox_compile_errors(coord_res: Optional[Dict[str, Any]]) -> Tuple[int, List[str]]:
    """
    Trích xuất số lượng và chi tiết lỗi compile từ kết quả trả về của MultiAgentCoordinator (nếu có).
    """
    if not isinstance(coord_res, dict):
        return 0, []

    errors: List[str] = []

    raw_compile_errors = coord_res.get("compile_errors")
    if isinstance(raw_compile_errors, list):
        errors.extend(str(e).strip() for e in raw_compile_errors if str(e).strip())
    elif isinstance(raw_compile_errors, str) and raw_compile_errors.strip():
        errors.append(raw_compile_errors.strip())

    for hist_key in ("cycles", "cycle_history", "history"):
        hist = coord_res.get(hist_key)
        if isinstance(hist, list):
            for item in hist:
                if isinstance(item, dict):
                    c_err = item.get("compile_error") or item.get("compile_errors")
                    if isinstance(c_err, list):
                        errors.extend(str(e).strip() for e in c_err if str(e).strip())
                    elif isinstance(c_err, str) and c_err.strip():
                        errors.append(c_err.strip())

    explicit_count = coord_res.get("compile_error_count")
    if isinstance(explicit_count, int) and explicit_count >= 0:
        return max(explicit_count, len(errors)), errors

    return len(errors), errors


def check_compile_errors(
    gen_content: str,
    workspace_dir: str,
    target_rel_path: str,
    language: str,
    coord_res: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Kiểm tra và đếm số lượng lỗi compile của tệp mã nguồn đầu ra,
    đồng thời thu thập thêm lỗi compile ghi nhận trong các vòng Sandbox (nếu có).
    """
    sandbox_err_count, sandbox_errs = extract_sandbox_compile_errors(coord_res)
    compile_errors: List[str] = []

    clean_gen = _strip_markdown_fences(gen_content) if gen_content else ""
    if not clean_gen.strip():
        compile_errors.append("Generated target file content is empty.")
        return {
            "compile_success": False,
            "compile_error_count": 1,
            "compile_errors": compile_errors,
            "sandbox_compile_error_count": sandbox_err_count,
            "sandbox_compile_errors": sandbox_errs,
        }

    target_full_path = os.path.join(workspace_dir, target_rel_path)

    if language != "python" and target_rel_path:
        os.makedirs(os.path.dirname(target_full_path), exist_ok=True)
        with open(target_full_path, "w", encoding="utf-8") as f:
            f.write(clean_gen)

    if language == "python":
        try:
            compile(clean_gen, target_rel_path or "<generated>", "exec")
        except SyntaxError as e:
            err_msg = f"Line {e.lineno}: {e.msg}"
            if e.text:
                err_msg += f" | {e.text.strip()}"
            compile_errors.append(err_msg)
        except Exception as e:
            compile_errors.append(str(e))

    elif language == "java" and shutil.which("javac") and os.path.exists(target_full_path):
        try:
            inferred_root = _infer_java_source_root(clean_gen, workspace_dir, target_rel_path)
            candidate_roots = [
                inferred_root,
                os.path.join(workspace_dir, "_java_stubs"),
                os.path.dirname(target_full_path),
                workspace_dir,
            ]
            seen_roots = []
            for r in candidate_roots:
                r_abs = os.path.abspath(r)
                if os.path.isdir(r_abs) and r_abs not in seen_roots:
                    seen_roots.append(r_abs)
            sourcepath = os.pathsep.join(seen_roots)

            with tempfile.TemporaryDirectory() as tmp_dir:
                proc = subprocess.run(
                    [
                        "javac",
                        "-encoding", "UTF-8",
                        "-proc:none",
                        "-Xlint:none",
                        "-sourcepath", sourcepath,
                        "-d", tmp_dir,
                        target_full_path,
                    ],
                    cwd=workspace_dir,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=30,
                )
                if proc.returncode != 0:
                    output = (proc.stderr or proc.stdout or "").strip()
                    err_lines = [l.strip() for l in output.splitlines() if re.search(r":\s*error:", l)]
                    compile_errors = err_lines if err_lines else ([output] if output else ["javac failed"])
        except Exception as e:
            compile_errors.append(f"javac execution error: {e}")

    elif language == "typescript" and shutil.which("tsc") and os.path.exists(target_full_path):
        try:
            proc = subprocess.run(
                ["tsc", "--noEmit", "--pretty", "false", target_full_path],
                cwd=workspace_dir,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
            if proc.returncode != 0:
                output = (proc.stdout or proc.stderr or "").strip()
                err_lines = [l.strip() for l in output.splitlines() if re.search(r"error TS\d+:", l)]
                compile_errors = err_lines if err_lines else ([output] if output else ["tsc failed"])
        except Exception as e:
            compile_errors.append(f"tsc execution error: {e}")

    elif language == "csharp" and shutil.which("csc") and os.path.exists(target_full_path):
        try:
            with tempfile.TemporaryDirectory() as tmp_dir:
                out_dll = os.path.join(tmp_dir, "check.dll")
                proc = subprocess.run(
                    ["csc", "/nologo", "/t:library", f"/out:{out_dll}", target_full_path],
                    cwd=workspace_dir,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=30,
                )
                if proc.returncode != 0:
                    output = (proc.stdout or proc.stderr or "").strip()
                    err_lines = [l.strip() for l in output.splitlines() if re.search(r"error CS\d+:", l)]
                    compile_errors = err_lines if err_lines else ([output] if output else ["csc failed"])
        except Exception as e:
            compile_errors.append(f"csc execution error: {e}")

    else:
        if sandbox_err_count > 0:
            compile_errors = list(sandbox_errs)
        elif isinstance(coord_res, dict) and coord_res.get("success") is False:
            compile_errors.append("Compiler/Sandbox reported failure.")

    compile_error_count = len(compile_errors)
    return {
        "compile_success": compile_error_count == 0,
        "compile_error_count": compile_error_count,
        "compile_errors": compile_errors,
        "sandbox_compile_error_count": sandbox_err_count,
        "sandbox_compile_errors": sandbox_errs,
    }


def _cleanup_workspace(workspace_dir: str) -> None:
    """Xóa sạch thư mục workspace của một task để tránh đầy ổ đĩa."""
    if not workspace_dir or not os.path.exists(workspace_dir):
        return

    for _ in range(3):
        try:
            shutil.rmtree(workspace_dir)
            return
        except PermissionError:
            time.sleep(0.2)
        except Exception as e:
            print(f"⚠️ Không thể xóa workspace '{workspace_dir}': {e}")
            return

    shutil.rmtree(workspace_dir, ignore_errors=True)


async def run_single_sample(
    sample_idx: int,
    sample: Dict[str, Any],
    args,
    mode_config: Dict[str, Any]
) -> Dict[str, Any]:
    metadata = sample.get("metadata", {})
    task_id = metadata.get("task_id", f"sample_{sample_idx}")
    safe_task_id = str(task_id).replace("/", "_").replace("\\", "_").replace(":", "_")
    repo = metadata.get("repository", "unknown_repo")
    groundtruth = sample.get("groundtruth", "").strip()

    sample_workspace_dir = os.path.join(args.output_dir, f"sample_{safe_task_id}")
    target_rel_path = metadata.get("file", "")
    start_t = time.time()

    try:
        _cleanup_workspace(sample_workspace_dir)
        target_rel_path, cfc_text = prepare_sample_workspace(sample, sample_workspace_dir, args.language)

        prompt_raw = sample.get("prompt", "")
        right_raw = sample.get("right_context", "")
        cfc_section = (
            f"\n\nNgữ cảnh tham chiếu từ các tệp khác trong repository (chỉ đọc để hiểu API/chữ ký hàm; "
            f"KHÔNG copy nhầm tên biến nội bộ từ tệp khác nếu hàm hiện tại đã có biến cục bộ tương ứng):\n"
            f"```text\n{cfc_text}\n```"
        ) if cfc_text else ""

        marker = LANGUAGE_CONFIG.get(args.language, {}).get("marker", "# <COMPLETION_POINT>")
        enabled_agents = mode_config["enabled_agents"]

        requirements = [
            f"1. Coder sinh mã nguồn hoàn chỉnh cho tệp '{target_rel_path}', thay thế đúng vị trí `{marker}` bằng đoạn mã logic chuẩn xác (chỉ điền phần còn thiếu tại vị trí con trỏ, không lặp lại phần đầu dòng đã có trước `{marker}`).",
            f"2. Giữ nguyên toàn bộ cấu trúc, khoảng trắng và mã nguồn bên ngoài vị trí `{marker}`; ưu tiên sử dụng đúng tên biến/tham số đang có trong Prefix/Suffix của tệp '{target_rel_path}'.",
            "3. Không chỉnh sửa các tệp stub hoặc `crossfile_context_ref.*` (chỉ dùng để tham khảo).",
        ]
        if "tester" in enabled_agents:
            requirements.append("4. Tester sinh kịch bản kiểm thử (Test Harness) để kiểm tra các hàm/lớp của tệp.")
        if "reviewer" in enabled_agents:
            requirements.append(f"{len(requirements) + 1}. Sandbox biên dịch và thực thi test trên Compiler thật; Reviewer sẽ tự sửa lỗi nếu có lỗi biên dịch hoặc test.")

        task_prompt = (
            f"Hoàn thiện tệp mã nguồn '{target_rel_path}' trong dự án '{repo}' để trở thành một tệp hoàn chỉnh, "
            f"thay thế vị trí marker `{marker}` bằng đoạn mã logic chuẩn xác.\n"
            f"Ngôn ngữ đích: {args.language}.{cfc_section}\n\n"
            f"Mã nguồn trước vị trí cần điền (Prefix):\n```{args.language}\n{prompt_raw}\n```\n\n"
            f"Mã nguồn sau vị trí cần điền (Suffix):\n```{args.language}\n{right_raw}\n```\n\n"
            f"Yêu cầu:\n" + "\n".join(requirements)
        )

        print("\n" + "═" * 70)
        print(f"🎯 [CrossCodeEval] Mẫu #{sample_idx} | Task ID: {task_id} | Repo: {repo}")
        print(f"📁 Tệp đích: {target_rel_path}")
        print(f"🔑 Groundtruth: {groundtruth}")
        print("═" * 70)

        coordinator = MultiAgentCoordinator(
            output_dir=sample_workspace_dir,
            max_cycles=args.cycles,
            use_docker=args.docker,
            enable_shared_memory=args.share_mem,
            enabled_agents=enabled_agents,
            enable_reviewer_tools=mode_config["reviewer_tools"],
            enable_reviewer_skills=mode_config["reviewer_skills"],
        )

        start_t = time.time()
        coord_res = await coordinator.run(
            task_prompt=task_prompt,
            input_folder=sample_workspace_dir,
            target_language=args.language
        )
        elapsed = time.time() - start_t
        success = coord_res.get("success", False)
        generated_files = coord_res.get("files", {})

        gen_content = generated_files.get(target_rel_path, "")
        if not gen_content:
            target_norm = target_rel_path.replace("\\", "/").lstrip("./")
            for k, v in generated_files.items():
                if k.replace("\\", "/").lstrip("./") == target_norm:
                    gen_content = v
                    break
        if not gen_content:
            for k, v in generated_files.items():
                if os.path.basename(k) == os.path.basename(target_rel_path):
                    gen_content = v
                    break
        if not gen_content:
            disk_target = os.path.join(sample_workspace_dir, target_rel_path)
            if os.path.exists(disk_target):
                with open(disk_target, "r", encoding="utf-8", errors="replace") as f:
                    gen_content = f.read()

        prediction = extract_prediction_from_generated(gen_content, prompt_raw, right_raw, marker=marker)
        prediction = _strip_trailing_inline_comment(prediction, args.language)

        compile_info = check_compile_errors(
            gen_content=gen_content,
            workspace_dir=sample_workspace_dir,
            target_rel_path=target_rel_path,
            language=args.language,
            coord_res=coord_res,
        )
        compile_success = compile_info["compile_success"]
        compile_error_count = compile_info["compile_error_count"]
        compile_errors = compile_info["compile_errors"]

        em_match = 1.0 if prediction.strip() == groundtruth else 0.0
        es_score = compute_edit_similarity(prediction, groundtruth)

        print(f"\n📊 [ĐÁNH GIÁ MẪU #{sample_idx}]")
        print(f"   * Dự đoán (Prediction) : {prediction}")
        print(f"   * Chuẩn (Groundtruth)  : {groundtruth}")
        print(f"   * Exact Match (EM)     : {'✅ ĐẠT (1.0)' if em_match == 1.0 else '❌ CHƯA ĐẠT (0.0)'}")
        print(f"   * Edit Similarity (ES) : {es_score:.2f}%")
        print(f"   * Compile Check        : {'✅ KHÔNG LỖI (0 lỗi)' if compile_success else f'❌ {compile_error_count} LỖI'}")
        if compile_errors:
            print(f"   * Chi tiết lỗi compile : {compile_errors[0]}")
        print(f"   * Compiler Sandbox     : {'✅ THÀNH CÔNG' if success else '❌ THẤT BẠI'}")

        result_data = {
            "sample_index": sample_idx,
            "task_id": task_id,
            "repository": repo,
            "file": target_rel_path,
            "language": args.language,
            "mode": args.mode,
            "groundtruth": groundtruth,
            "prediction": prediction,
            "exact_match": em_match,
            "edit_similarity": es_score,
            "compile_success": compile_success,
            "compile_error_count": compile_error_count,
            "compile_errors": compile_errors,
            "sandbox_compile_error_count": compile_info["sandbox_compile_error_count"],
            "success": success,
            "total_cycles": coord_res.get("total_cycles", 0),
            "execution_time_seconds": round(elapsed, 2),
            "output_directory": sample_workspace_dir
        }
        return result_data

    except Exception as e:
        print(f"❌ Lỗi khi thực thi mẫu {task_id}: {e}")
        return {
            "sample_index": sample_idx,
            "task_id": task_id,
            "repository": repo,
            "file": target_rel_path,
            "language": args.language,
            "mode": args.mode,
            "groundtruth": groundtruth,
            "prediction": "",
            "exact_match": 0.0,
            "edit_similarity": 0.0,
            "compile_success": False,
            "compile_error_count": 1,
            "compile_errors": [str(e)],
            "sandbox_compile_error_count": 0,
            "error": str(e),
            "success": False,
            "execution_time_seconds": round(time.time() - start_t, 2)
        }

    finally:
        if not getattr(args, "keep_workspace", False):
            _cleanup_workspace(sample_workspace_dir)


async def main_async(args):
    mode_config = SYSTEM_MODES[args.mode]
    os.makedirs(args.output_dir, exist_ok=True)

    results_file = args.save_results or os.path.join(args.output_dir, "results_crosseval.jsonl")
    os.makedirs(os.path.dirname(os.path.abspath(results_file)), exist_ok=True)

    print("\n" + "=" * 70)
    print("🚀 KHỞI CHẠY BENCHMARK: CrossCodeEval")
    print(f"📋 Chế độ (Mode): {args.mode}")
    print(f"🌐 Ngôn ngữ: {args.language} | Retriever: {args.retriever} | Setting: {args.setting}")
    print(f"📊 Chỉ số đo lường: Exact Match (EM) & Edit Similarity (ES)")
    print(f"🔄 Vòng lặp tối đa: {args.cycles} | Shared Memory: {args.share_mem} | Docker: {args.docker}")
    print(f"📁 Thư mục kết quả: {args.output_dir}")
    print("=" * 70 + "\n")

    dataset = get_dataset_lines(args)
    total_in_data = len(dataset)
    print(f"📊 Tổng số mẫu trong dataset: {total_in_data}")

    if args.task_id:
        dataset = [d for d in dataset if d.get("metadata", {}).get("task_id") == args.task_id]
        print(f"🔍 Đã lọc theo task_id '{args.task_id}': tìm thấy {len(dataset)} mẫu.")

    start = max(0, args.start_idx)
    if args.limit and args.limit > 0:
        samples_to_run = dataset[start:start + args.limit]
    else:
        samples_to_run = dataset[start:]

    if start == 0 and not args.task_id and os.path.exists(results_file):
        os.remove(results_file)

    print(f"🚀 Bắt đầu thực thi {len(samples_to_run)} mẫu (từ vị trí {start})...\n")

    all_results = []
    total_em = 0.0
    total_es = 0.0
    total_compile_success = 0
    total_compile_failed = 0
    total_compile_errors = 0
    total_sandbox_compile_errors = 0

    for i, sample in enumerate(samples_to_run):
        current_idx = start + i
        res = await run_single_sample(current_idx, sample, args, mode_config)
        all_results.append(res)
        total_em += res.get("exact_match", 0.0)
        total_es += res.get("edit_similarity", 0.0)

        err_cnt = res.get("compile_error_count", 0)
        total_compile_errors += err_cnt
        total_sandbox_compile_errors += res.get("sandbox_compile_error_count", 0)
        if res.get("compile_success", False):
            total_compile_success += 1
        else:
            total_compile_failed += 1

        with open(results_file, "a", encoding="utf-8") as f:
            f.write(json.dumps(res, ensure_ascii=False) + "\n")

    total_run = len(all_results)
    avg_em = (total_em / total_run * 100.0) if total_run > 0 else 0.0
    avg_es = (total_es / total_run) if total_run > 0 else 0.0
    compile_pass_rate = (total_compile_success / total_run * 100.0) if total_run > 0 else 0.0

    print("\n" + "═" * 70)
    print("🏁 [TỔNG KẾT BENCHMARK CROSSCODEEVAL]")
    print(f"- Tổng số mẫu đã chạy            : {total_run}")
    print(f"- Exact Match (EM)               : {total_em:.0f}/{total_run} ({avg_em:.2f}%)")
    print(f"- Edit Similarity (ES) trung bình: {avg_es:.2f}%")
    print(f"- Compile thành công             : {total_compile_success}/{total_run} ({compile_pass_rate:.2f}%)")
    print(f"- Số mẫu bị lỗi compile          : {total_compile_failed}/{total_run}")
    print(f"- Tổng số lỗi compile            : {total_compile_errors}")
    if total_sandbox_compile_errors > 0:
        print(f"- Tổng lỗi compile trong Sandbox : {total_sandbox_compile_errors}")
    print(f"- Tệp kết quả chi tiết           : {results_file}")
    print("═" * 70 + "\n")


def main():
    args = parse_arguments()
    asyncio.run(main_async(args))


if __name__ == "__main__":
    main()