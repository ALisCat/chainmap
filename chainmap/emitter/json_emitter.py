"""JSON 输出：机器可读的完整结构化结果。"""
from __future__ import annotations

import json

from ..models import ScanResult


def emit_json(result: ScanResult, indent: int = 2) -> str:
    return json.dumps(result.to_dict(), ensure_ascii=False, indent=indent)
