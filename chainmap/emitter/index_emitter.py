"""轻量索引输出：给"读不完完整 JSON"的消费方做导航层。

完整 `chainmap.json` 在大项目上是几十 MB（实测 3210 个接口 39 MB），任何
LLM agent 都不可能整体读进上下文。索引文件只保留"定位与筛选"必需的字段，
压到主文件的 3%~6%，消费方先读索引挑选目标，再按 `id` 回主文件取那一条。

索引不是主文件的副本：`nodes`、`symbol.param_details`、实体字段详情一律不放。
两者由同一次扫描产出，`id` 一一对应。
"""
from __future__ import annotations

import json

from ..models import SCHEMA_VERSION, Chain, ScanResult


def _summary(chain: Chain) -> dict:
    ep = chain.endpoint
    return {
        "id": ep.id,
        "http_method": ep.http_method,
        "http_method_effective": ep.http_method_effective,
        "path": ep.path,
        "title": ep.title,
        "handler": f"{ep.handler_class.rsplit('.', 1)[-1]}.{ep.handler_method}",
        "language": ep.language,
        "tags": ep.tags,
        "auth": [a.get("expr", "") for a in ep.auth],
        "entities": [e.name for e in chain.entities],
        "nodes": len(chain.nodes),
        "depth": chain.resolved_depth,
        "location": f"{ep.location.file}:{ep.location.line}",
    }


def emit_index(result: ScanResult) -> str:
    """产出索引 JSON（紧凑格式，体积优先）。"""
    payload = {
        "schema_version": SCHEMA_VERSION,
        "source": "chainmap.json",
        "project_root": result.project_root,
        "count": len(result.chains),
        "endpoints": [_summary(c) for c in result.chains],
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def chain_file_name(chain: Chain) -> str:
    """单条链路的分片文件名：`<endpoint.id>.json`。"""
    return f"{chain.endpoint.id}.json"


def emit_chain_doc(chain: Chain) -> str:
    """单条链路分片：与主文件里那一条完全一致，外加定位用的 endpoint_id。"""
    payload = {
        "schema_version": SCHEMA_VERSION,
        "source": "chainmap.json",
        "endpoint_id": chain.endpoint.id,
        "chain": chain.to_dict(),
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)
