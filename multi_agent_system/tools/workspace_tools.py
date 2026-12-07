"""Workspace file-management tools for the reviewer agent."""

from pathlib import Path
from typing import List, Optional

from langchain_core.tools import BaseTool
from langchain_community.agent_toolkits import FileManagementToolkit

from .search_code_tool import SearchCodeTool


class WorkspaceTools:
    """
    Tập hợp và quản lý các công cụ File Management cho Reviewer Agent
    sử dụng FileManagementToolkit từ LangChain và Custom SearchCodeTool.
    """

    def __init__(
        self,
        workspace_dir: str,
        selected_tools: Optional[List[str]] = None
    ):
        self.workspace_dir = Path(workspace_dir).resolve()
        if not self.workspace_dir.exists():
            raise FileNotFoundError(f"Thư mục workspace không tồn tại: {self.workspace_dir}")

        self.selected_tools = selected_tools

        # Tách selected_tools cho FileManagementToolkit (loại bỏ search_code nếu có)
        toolkit_tools = None
        if selected_tools is not None:
            toolkit_tools = [t for t in selected_tools if t != "search_code"]

        self.toolkit = FileManagementToolkit(
            root_dir=str(self.workspace_dir),
            selected_tools=toolkit_tools
        )

    def get_tools(self) -> List[BaseTool]:
        """Trả về danh sách các LangChain BaseTool bao gồm cả search_code."""
        tools = self.toolkit.get_tools()

        # Thêm SearchCodeTool nếu không chỉ định selected_tools hoặc selected_tools có chứa 'search_code'
        if self.selected_tools is None or "search_code" in self.selected_tools:
            tools.append(SearchCodeTool(workspace_dir=self.workspace_dir))

        return tools

    @classmethod
    def get_tool_definitions(cls, workspace_dir: str, selected_tools: Optional[List[str]] = None) -> List[dict]:
        instance = cls(workspace_dir=workspace_dir, selected_tools=selected_tools)
        tools = instance.get_tools()
        
        definitions = []
        for tool in tools:
            schema = {}
            if tool.args_schema:
                if hasattr(tool.args_schema, "model_json_schema"):
                    schema = tool.args_schema.model_json_schema()
                elif hasattr(tool.args_schema, "schema"):
                    schema = tool.args_schema.schema()
                    
            definitions.append({
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": schema
                }
            })
        return definitions