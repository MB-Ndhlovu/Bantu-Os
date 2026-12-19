"""
Built-in tools for Bantu OS agents.

Each tool is a plain callable that can be registered with AgentManager
or Kernel. Keep implementations minimal and dependency-light.
"""

from .browser import open_url
from .calculator import calculate
from .file_manager import delete_file, list_files, read_file, write_file
from .filesystem import list_dir, read_text
from .web_search import web_search

__all__ = [
    "calculate",
    "delete_file",
    "list_dir",
    "list_files",
    "open_url",
    "read_file",
    "read_text",
    "web_search",
    "write_file",
]
