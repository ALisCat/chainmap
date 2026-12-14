"""Mermaid 输出：链路可视化图。"""
from __future__ import annotations

from ..models import Chain, ScanResult

LAYER_SHAPE = {
    "controller": ("([", "])"),
    "client": ("[[", "]]"),
    "service": ("[", "]"),
    "service_impl": ("[", "]"),
    "mapper": ("[(", "))"),
    "handler": ("[", "]"),
    "unknown": ("[", "]"),
}


def _escape(text: str) -> str:
    return text.replace('"', "'").replace("|", "\\|")


def _chain_graph(chain: Chain, idx: int) -> list[str]:
    ep = chain.endpoint
    title = _escape(f"{ep.http_method} {ep.path}")
    lines = [f"subgraph chain_{idx}[\"{title}\"]"]
    for j, node in enumerate(chain.nodes):
        nid = f"n{idx}_{j}"
        shape = LAYER_SHAPE.get(node.layer, ("[", "]"))
        label = _escape(f"{node.layer}: {node.method_name}")
        lines.append(f"  {nid}{shape[0]}\"{label}\"{shape[1]}")
    for j, node in enumerate(chain.nodes):
        if node.parent is not None and 0 <= node.parent < len(chain.nodes):
            parent = f"n{idx}_{node.parent}"
            lines.append(f"  {parent} --> n{idx}_{j}")
    lines.append("end")
    return lines


def emit_mermaid(result: ScanResult) -> str:
    lines = ["flowchart TD"]
    for i, chain in enumerate(result.chains, 1):
        lines.extend(_chain_graph(chain, i))
    if not result.chains:
        lines.append("  empty[\"未发现接口\"]")
    return "\n".join(lines)
