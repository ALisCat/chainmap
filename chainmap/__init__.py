"""chainmap — 多语言接口链路静态扫描工具。"""
from .core.pipeline import build_adapters, scan_project
from .models import Chain, Endpoint, ScanResult, ScanStats

__version__ = "3.4.0"
__all__ = ["scan_project", "build_adapters", "ScanResult", "Chain", "Endpoint", "ScanStats"]
