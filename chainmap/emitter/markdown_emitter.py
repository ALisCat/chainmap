"""Markdown 输出：便于阅读与归档的链路报告。"""
from __future__ import annotations

from ..models import Chain, ChainNode, ScanResult

LAYER_LABEL = {
    "controller": "Controller", "client": "Client", "service": "Service",
    "service_impl": "ServiceImpl", "mapper": "Mapper", "handler": "Handler",
    "unknown": "Other",
}


def _is_last_child(nodes: list[ChainNode], idx: int) -> bool:
    """判断第 idx 个节点是否是其父节点的最后一个子节点。"""
    node = nodes[idx]
    if node.parent is None or node.parent < 0:
        return True
    siblings = [i for i, n in enumerate(nodes) if n.parent == node.parent]
    return not siblings or siblings[-1] == idx


def _tree_prefix(nodes: list[ChainNode], idx: int) -> str:
    """按 parent 链生成树状缩进前缀，如 '│  └─ '。根节点返回空串。"""
    node = nodes[idx]
    if node.parent is None or node.parent < 0:
        return ""
    ancestors: list[int] = []
    cur = node.parent
    while cur is not None and cur >= 0 and nodes[cur].parent is not None and nodes[cur].parent >= 0:
        ancestors.append(cur)
        cur = nodes[cur].parent
    ancestors.reverse()
    parts = ["   " if _is_last_child(nodes, a) else "│  " for a in ancestors]
    parts.append("└─ " if _is_last_child(nodes, idx) else "├─ ")
    return "".join(parts)


def emit_markdown(result: ScanResult) -> str:
    s = result.stats
    lines = [
        "# 接口链路扫描报告",
        "",
        f"项目根目录：`{result.project_root}`",
        "",
        "## 概览",
        "",
        "| 指标 | 数值 |",
        "| --- | --- |",
        f"| 扫描文件 | {s.files_scanned} |",
        f"| 失败文件 | {s.files_failed} |",
        f"| 索引符号 | {s.symbols_indexed} |",
        f"| 发现接口 | {s.endpoints_found} |",
        f"| 构建链路 | {s.chains_built} |",
    ]
    if s.languages:
        lines.append("| 语言分布 | " + ", ".join(f"{k}: {v}" for k, v in s.languages.items()) + " |")
    lines.extend(["", "## 接口链路", ""])

    for i, chain in enumerate(result.chains, 1):
        ep = chain.endpoint
        lines.extend([
            f"### {i}. {ep.http_method} {ep.path}",
            "",
        ])
        if ep.title:
            lines.append(f"- 说明：**{ep.title}**")
        lines.extend([
            f"- 处理器：`{ep.handler_class}.{ep.handler_method}`",
            f"- 源码：`{ep.location.file}:{ep.location.line}`",
        ])
        if ep.tags:
            lines.append(f"- 分组：{', '.join(ep.tags)}")
        if ep.auth:
            lines.append("- 权限：" + "; ".join(f"`{a['expr']}`" for a in ep.auth))
        flags = [x for x in (("已废弃" if ep.deprecated else ""), ("文档隐藏" if ep.hidden else "")) if x]
        if flags:
            lines.append("- 状态：" + " / ".join(flags))
        if chain.entities:
            ents = ", ".join(f"`{e.name}`({'/'.join(e.roles)})" for e in chain.entities)
            lines.append(f"- 实体：{ents}")
        lines.extend(["", "| 层级 | 方法 | 源码位置 | 调用方 | 备注 |", "| --- | --- | --- | --- | --- |"])
        for j, node in enumerate(chain.nodes):
            label = LAYER_LABEL.get(node.layer, node.layer)
            loc = f"{node.location.file}:{node.location.line}" if node.location else "-"
            caller = "接口入口" if j == 0 or node.parent is None else f"#{node.parent + 1} {chain.nodes[node.parent].method_name}"
            prefix = _tree_prefix(chain.nodes, j)
            lines.append(f"| {label} | `{prefix}{node.method_name}` | `{loc}` | {caller} | {node.note} |")
        if chain.warnings:
            lines.append("")
            lines.append("> 提示：" + "; ".join(chain.warnings))
        lines.append("")
    return "\n".join(lines)
