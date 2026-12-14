"""扫描流水线编排。"""
from __future__ import annotations

from pathlib import Path
from collections import defaultdict
import re

from ..adapters.java import JavaAdapter
from ..models import Chain, Endpoint, EntityDef, ScanResult, ScanStats, TypeRef
from .adapter import LanguageAdapter
from .indexer import Indexer
from .resolver import ResolveConfig, Resolver
from .scanner import Scanner

# 全部可用语言。Java 是硬依赖直接导入，其余按需导入（缺 grammar 时可选跳过）。
ALL_LANGUAGES: tuple[str, ...] = ("java", "go", "python", "typescript")
_OPTIONAL_ADAPTERS: dict[str, tuple[str, str]] = {
    "go": ("chainmap.adapters.go", "GoAdapter"),
    "python": ("chainmap.adapters.python", "PythonAdapter"),
    "typescript": ("chainmap.adapters.typescript", "TypeScriptAdapter"),
}


def _load_adapter(name: str) -> LanguageAdapter:
    """实例化单个适配器；grammar 未安装时统一抛 RuntimeError。"""
    if name == "java":
        return JavaAdapter()
    module_name, cls_name = _OPTIONAL_ADAPTERS[name]
    import importlib
    try:
        mod = importlib.import_module(module_name)
        return getattr(mod, cls_name)()
    except ImportError as exc:
        raise RuntimeError(f"语言 {name} 的 grammar 未安装：{exc}") from exc


def build_adapters_with_skips(
    names: list[str] | None = None,
) -> tuple[dict[str, LanguageAdapter], list[str]]:
    """加载适配器，并回传因 grammar 缺失而未启用的语言。

    `names=None` 表示自动模式：加载全部语言，某个语言的 grammar 没装就跳过它
    并记入返回值（CLI 与 SDK 的默认行为一致，都是"能扫的全扫"）。
    显式指定 `names` 时语义相反——用户点名要这个语言，grammar 缺失必须报错，
    否则会拿到"扫了但结果为空"的假象。
    """
    strict = names is not None
    targets = list(dict.fromkeys(names)) if names else list(ALL_LANGUAGES)
    unknown = [n for n in targets if n not in ALL_LANGUAGES]
    if unknown:
        raise ValueError(
            f"不支持的语言：{', '.join(unknown)}（可选：{', '.join(ALL_LANGUAGES)}）"
        )

    adapters: dict[str, LanguageAdapter] = {}
    skipped: list[str] = []
    for name in targets:
        try:
            adapter = _load_adapter(name)
        except RuntimeError:
            if strict:
                raise
            skipped.append(name)
            continue
        adapter.setup()
        adapters[name] = adapter
    return adapters, skipped


def build_adapters(names: list[str] | None = None) -> dict[str, LanguageAdapter]:
    """兼容入口：只返回适配器字典，丢弃跳过信息。"""
    adapters, _ = build_adapters_with_skips(names)
    return adapters


def _dedup_endpoints(endpoints: list[Endpoint]) -> tuple[list[Endpoint], int]:
    """按 (http_method, path, handler_class) 合并重复接口，保证 endpoint.id 唯一。

    大项目里同一条路由常出现多份源码实现：多模块重复实现（如 module-a 与 module-b
    各有同名同包的 Controller），或整目录拷贝残留（`xxx - 副本`）。它们产出相同的 id，
    直接放进结果会破坏"id 是接口主键"的契约。

    合并策略：保留先出现的一条作为主记录，其余位置写入主记录的 duplicates，
    不丢失"这个接口还有其它实现"这条审计信息。
    """
    kept: dict[tuple[str, str, str, str], Endpoint] = {}
    merged = 0
    for ep in endpoints:
        # 方法名也进 key：Spring 允许同一类里多个方法映射同一路径（靠参数区分），
        # 少这一维会把真实的不同接口错误合并。
        key = (ep.http_method, ep.path, ep.handler_class, ep.handler_method)
        primary = kept.get(key)
        if primary is None:
            kept[key] = ep
            continue
        primary.duplicates.append({
            "file": ep.location.file,
            "line": ep.location.line,
            "column": ep.location.column,
            "handler_method": ep.handler_method,
            "id": ep.id,
        })
        merged += 1
    return list(kept.values()), merged


def _package_of(qualified_name: str) -> str:
    """取限定名的包部分：`a.b.C.m` -> `a.b.C`（去掉方法段）。"""
    parts = [p for p in qualified_name.split(".") if p]
    return ".".join(parts[:-1])


def _dedup_entity_defs(defs: list[EntityDef]) -> list[EntityDef]:
    """按 qualified_name 去重，保留首次出现的定义。

    大项目里同名同包的类可能出现在多个模块（如 `*-api` 与 `*-biz` 各有一份
    拷贝），内容通常一致；保留一份即可，其余体积不值得。
    """
    seen: set[str] = set()
    out: list[EntityDef] = []
    for d in defs:
        if not d.qualified_name or d.qualified_name in seen:
            continue
        seen.add(d.qualified_name)
        out.append(d)
    return out


class _TypeResolver:
    """把源码里的简单类型名解析成限定名。

    三档策略，宁可留空也不错：
    1. 全局唯一同名类 → 直接采用；
    2. 有多个同名类，但其中恰好一个与引用方同包 → 采用同包那个；
    3. 仍然有歧义 → 留空，让下游知道解析不出来，而不是随便给一个。
    """

    def __init__(self, defs: list[EntityDef]) -> None:
        self._by_name: dict[str, list[EntityDef]] = defaultdict(list)
        for d in defs:
            self._by_name[d.name].append(d)

    def pick(self, name: str, hint_pkg: str) -> str:
        if not name:
            return ""
        if "." in name:  # 源码里写的就是限定名
            return name
        cands = self._by_name.get(name)
        if not cands:
            return ""
        if len(cands) == 1:
            return cands[0].qualified_name
        if hint_pkg:
            same_pkg = [c for c in cands if c.package == hint_pkg]
            if len(same_pkg) == 1:
                return same_pkg[0].qualified_name
        return ""


def _resolve_entity_refs(
    chains: list[Chain], resolver: _TypeResolver
) -> None:
    """把引用处的简单名解析成限定名，就地写回 `qualified_name`。

    三档策略，宁可留空也不错：
    1. 全局唯一同名类 → 直接采用；
    2. 有多个同名类，但其中恰好一个与引用方同包 → 采用同包那个；
    3. 仍然有歧义 → 留空，让下游知道"这里解析不出来"，而不是随便给一个。
    """
    for chain in chains:
        ep = chain.endpoint
        ep_pkg = _package_of(ep.handler_class)
        for ref in ep.entities:
            ref.qualified_name = resolver.pick(ref.name, ep_pkg)

        # 链路级聚合：同一实体名可能被多处引用，取各引用解析结果里唯一的值
        resolved: dict[str, set[str]] = defaultdict(set)
        for node in chain.nodes:
            if not node.symbol:
                continue
            node_pkg = _package_of(node.symbol.qualified_name)
            for ref in node.symbol.entities:
                ref.qualified_name = resolver.pick(ref.name, node_pkg)
                if ref.qualified_name:
                    resolved[ref.name].add(ref.qualified_name)
        for ref in ep.entities:
            if ref.qualified_name:
                resolved[ref.name].add(ref.qualified_name)
        for summary in chain.entities:
            found = resolved.get(summary.name) or set()
            summary.qualified_name = next(iter(found)) if len(found) == 1 else ""


def _resolve_extends_refs(entities: list[EntityDef], resolver: _TypeResolver) -> None:
    """给每个实体的 `extends` 补上限定名（`extends_refs`）。

    `extends` 保持源码裸名不动，限定名只放进 `extends_refs`（纯增量，不破坏
    既有形状）。实测一个项目里 344 个实体继承同一个 `BaseEntity`，其字段是
    createBy/createTime/updateBy/updateTime；没有限定名，下游无法沿继承链
    拿到这些审计字段。
    """
    for d in entities:
        d.extends_refs = [
            TypeRef(name=n, qualified_name=resolver.pick(n, d.package))
            for n in d.extends
        ]


# 处理器方法名前缀 → 读写倾向。只用于 `@RequestMapping` 未声明 method 时的兜底，
# 命中不了就保持 ANY —— 这类接口宁可标注"推不出"，也不硬猜。
_READ_HANDLER = re.compile(
    r"^(get|list|query|find|page|search|count|detail|info|select|load|fetch|"
    r"check|exists|valid|verify|download|export|view|show|read)",
    re.IGNORECASE,
)
_WRITE_HANDLER = re.compile(
    r"^(add|save|create|insert|update|modify|edit|delete|remove|del|batch|"
    r"import|upload|submit|send|push|bind|unbind|reset|cancel|confirm|audit|"
    r"sync|exec|run|transfer|pay|refund|receive|handle|regist)",
    re.IGNORECASE,
)
_HTTP_VERBS = {"GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS", "TRACE"}


def _method_from_annotation(endpoint: Endpoint) -> str:
    """从 `@RequestMapping(method = RequestMethod.XXX)` 取值；取不到返回空串。"""
    kv = endpoint.annotation_args.get("requestmapping") or {}
    raw = kv.get("method")
    if isinstance(raw, list):
        raw = raw[0] if raw else None
    if not isinstance(raw, str):
        return ""
    tail = raw.strip().rsplit(".", 1)[-1].upper()
    return tail if tail in _HTTP_VERBS else ""


def _apply_effective_http_method(chains: list[Chain]) -> None:
    """为每个接口补 `http_method_effective` / `http_method_source`。

    `http_method` 与 `endpoint.id` 一律不动（改它会让全部历史产物失效），
    这里只补"下游判断读写要用"的那一维，并注明推断来源：
    declared（注解本身就是具体方法）> annotation（method 参数）>
    handler_name（方法名前缀）> unknown（不猜）。
    """
    for chain in chains:
        ep = chain.endpoint
        if ep.http_method != "ANY":
            ep.http_method_effective = ep.http_method
            ep.http_method_source = "declared"
            continue

        from_ann = _method_from_annotation(ep)
        if from_ann:
            ep.http_method_effective = from_ann
            ep.http_method_source = "annotation"
            continue

        name = ep.handler_method
        if _READ_HANDLER.match(name):
            ep.http_method_effective = "GET"
            ep.http_method_source = "handler_name"
        elif _WRITE_HANDLER.match(name):
            ep.http_method_effective = "POST"
            ep.http_method_source = "handler_name"
        else:
            ep.http_method_effective = "ANY"
            ep.http_method_source = "unknown"


def scan_project(
    root: str | Path,
    languages: list[str] | None = None,
    excludes: set[str] | None = None,
    max_depth: int = 12,
    ignore_defaults: bool = True,
    emit_annotation_args: bool = True,
    emit_entity_fields: bool = True,
    include_tests: bool = False,
) -> ScanResult:
    """扫描项目；`languages=None` 表示自动启用所有已安装的语言适配器。"""
    root_path = Path(root).resolve()
    adapters, skipped_languages = build_adapters_with_skips(languages)
    for adapter in adapters.values():
        adapter.emit_annotation_args = emit_annotation_args
    scanner = Scanner(
        root_path, list(adapters.values()),
        ignores=excludes, use_default_ignores=ignore_defaults,
        include_tests=include_tests,
    )
    files, failed = scanner.scan()

    idx = Indexer().build(files)
    # 跨文件修正：Go 的路由前缀写在调用方，必须等所有文件解析完才能补全路径；
    # 必须在去重之前跑，否则 `POST ""` 与 `POST "/"` 会以不同 path 各留一条。
    for adapter in adapters.values():
        idx.endpoints = adapter.finalize(idx.endpoints)
    idx.endpoints, merged = _dedup_endpoints(idx.endpoints)
    resolver = Resolver(idx, adapters, ResolveConfig(max_depth=max_depth))
    chains = resolver.build_all()

    entities = _dedup_entity_defs(idx.entity_defs)
    if not emit_entity_fields:
        for d in entities:
            d.fields = []
    type_resolver = _TypeResolver(entities)
    _resolve_entity_refs(chains, type_resolver)
    _resolve_extends_refs(entities, type_resolver)
    _apply_effective_http_method(chains)

    stats = ScanStats(
        files_scanned=len(files),
        files_failed=len(failed),
        symbols_indexed=len(idx.symbols),
        endpoints_found=len(idx.endpoints),
        chains_built=len(chains),
        languages={name: sum(1 for f in files if f.adapter.name == name) for name in adapters},
        ignored_dirs=list(scanner.ignored_dirs),
        endpoints_merged=merged,
        unavailable_languages=skipped_languages,
        entities_indexed=len(entities),
    )
    return ScanResult(
        project_root=str(root_path), chains=chains, entities=entities, stats=stats
    )
