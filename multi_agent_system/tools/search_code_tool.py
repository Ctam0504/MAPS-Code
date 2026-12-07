import os
from pathlib import Path
from typing import Type

from langchain_core.tools import BaseTool
from pydantic import BaseModel

from .search_code_input import SearchCodeInput


class SearchCodeTool(BaseTool):
    name: str = "search_code"
    description: str = (
        "Tìm kiếm từ khóa, symbol, tên hàm, class hoặc đoạn mã trong tất cả các tệp mã nguồn "
        "thuộc workspace. Trả về danh sách đường dẫn tệp kèm số dòng chứa từ khóa."
    )
    args_schema: Type[BaseModel] = SearchCodeInput
    workspace_dir: Path

    def __init__(self, workspace_dir: Path, **kwargs):
        super().__init__(workspace_dir=workspace_dir, **kwargs)

    def _run(self, query: str) -> str:
        if not query or not query.strip():
            return "Lỗi: query tìm kiếm không được để trống."

        query_str = query.strip()
        matched_results = {}
        ignored_dirs = {".git", "__pycache__", "node_modules", "target", "build", "dist", ".idea", ".vscode"}

        try:
            for root, dirs, files in os.walk(self.workspace_dir):
                dirs[:] = [d for d in dirs if d not in ignored_dirs and not d.startswith(".")]
                for file in files:
                    if file.endswith((".class", ".o", ".obj", ".exe", ".bin", ".pyc")):
                        continue

                    full_path = Path(root) / file
                    try:
                        rel_path = full_path.relative_to(self.workspace_dir).as_posix()
                        with open(full_path, "r", encoding="utf-8", errors="ignore") as f:
                            for idx, line in enumerate(f, 1):
                                if query_str.lower() in line.lower():
                                    if rel_path not in matched_results:
                                        matched_results[rel_path] = []
                                    matched_results[rel_path].append(f"Dòng {idx}: {line.strip()[:150]}")
                    except Exception:
                        continue

            if not matched_results:
                return f"Không tìm thấy file nào chứa mã/từ khóa: '{query_str}'"

            output_lines = [f"Tìm thấy '{query_str}' trong {len(matched_results)} tệp:"]
            for rel_path, lines in matched_results.items():
                output_lines.append(f"\n📄 Tệp: `{rel_path}`")
                for line_preview in lines[:5]:  # Giới hạn 5 preview mỗi file
                    output_lines.append(f"  - {line_preview}")
                if len(lines) > 5:
                    output_lines.append(f"  ... (và {len(lines) - 5} vị trí khác)")

            return "\n".join(output_lines)
        except Exception as e:
            return f"Lỗi khi thực thi search_code: {str(e)}"
