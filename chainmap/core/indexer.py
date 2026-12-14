"""全局符号索引。

一次遍历把所有文件的符号、调用点、变量类型收进统一索引，
供链路解析器 O(1) 查询。这是"接口→实现类"绑定的基础。
"""
from __future__ import annotations

from collections import defaultdict
from bisect import bisect_right
from dataclasses import dataclass, field

from ..models import CallSite, Endpoint, EntityDef, EntityRef, LocalVar, Symbol
from .scanner import SourceFile


@dataclass
class Index:
    symbols: list[Symbol] = field(default_factory=list)
    endpoints: list[Endpoint] = field(default_factory=list)
    calls: list[CallSite] = field(default_factory=list)
    # 实体定义（类/接口 + 字段），按 qualified_name 去重后进顶层 entities[]
    entity_defs: list[EntityDef] = field(default_factory=list)
    methods_by_name: dict[str, list[Symbol]] = field(default_factory=lambda: defaultdict(list))
    types_by_name: dict[str, list[Symbol]] = field(default_factory=lambda: defaultdict(list))
    impls_of: dict[str, list[Symbol]] = field(default_factory=lambda: defaultdict(list))
    fields_by_name: dict[str, list[Symbol]] = field(default_factory=lambda: defaultdict(list))
    calls_of_method: dict[str, list[CallSite]] = field(default_factory=lambda: defaultdict(list))
    calls_by_receiver: dict[str, list[CallSite]] = field(default_factory=lambda: defaultdict(list))
    calls_by_method: dict[str, list[CallSite]] = field(default_factory=lambda: defaultdict(list))
    file_symbols: dict[str, list[Symbol]] = field(default_factory=lambda: defaultdict(list))
    file_locals: dict[str, list[LocalVar]] = field(default_factory=lambda: defaultdict(list))
    # 方法限定名 → {局部变量名: 声明类型}，用于 svc.Find() 这类局部变量调用绑定
    var_types: dict[str, dict[str, str]] = field(default_factory=dict)

    def summary(self) -> dict:
        return {
            "symbols": len(self.symbols),
            "endpoints": len(self.endpoints),
            "calls": len(self.calls),
            "types": len(self.types_by_name),
        }


class Indexer:
    def build(self, files: list[SourceFile]) -> Index:
        idx = Index()
        for sf in files:
            root = sf.adapter.parse(sf.source)
            if root.has_error:
                # 有语法错误仍尽力提取，记录但不中断
                pass
            eps = sf.adapter.extract_endpoints(root, sf.source, sf.rel_path, sf.package)
            syms = sf.adapter.extract_symbols(root, sf.source, sf.rel_path, sf.package)
            calls = sf.adapter.extract_calls(root, sf.source, sf.rel_path, sf.package)
            locals_list = sf.adapter.extract_locals(root, sf.source, sf.rel_path, sf.package)
            defs = sf.adapter.extract_entities(root, sf.source, sf.rel_path, sf.package)

            idx.endpoints.extend(eps)
            idx.symbols.extend(syms)
            idx.calls.extend(calls)
            idx.entity_defs.extend(defs)
            idx.file_symbols[sf.rel_path].extend(syms)
            idx.file_locals[sf.rel_path].extend(locals_list)

            for s in syms:
                if s.kind in ("method", "function"):
                    idx.methods_by_name[s.name].append(s)
                elif s.kind in ("class", "interface", "enum"):
                    idx.types_by_name[s.name].append(s)
                    for parent in s.implements:
                        idx.impls_of[parent.split(".")[-1]].append(s)
                elif s.kind == "field":
                    idx.fields_by_name[s.name].append(s)

            for c in calls:
                idx.calls_by_method[c.method].append(c)
                if c.receiver:
                    idx.calls_by_receiver[c.receiver].append(c)

        # 把调用点与局部变量归属到所在方法（按文件 + 行号区间近似）
        self._assign_to_methods(idx)
        return idx

    def _assign_to_methods(self, idx: Index) -> None:
        """按行号区间把调用点和局部变量挂到最近的祖先方法上。

        方法结束行不单独记录，用"下一个方法的起始行"作上界近似，
        对 Java/Go/Python/TS 都成立（方法不嵌套，嵌套函数极少）。
        """
        calls_by_file: dict[str, list[CallSite]] = defaultdict(list)
        for c in idx.calls:
            calls_by_file[c.location.file].append(c)

        for path, syms in idx.file_symbols.items():
            methods = sorted(
                (s for s in syms if s.kind in ("method", "function")),
                key=lambda s: s.location.line,
            )
            if not methods:
                continue
            starts = [m.location.line for m in methods]

            def owner_of(line: int) -> str:
                i = bisect_right(starts, line) - 1
                return methods[i].qualified_name if i >= 0 else ""

            for c in calls_by_file.get(path, []):
                owner = owner_of(c.location.line)
                if owner:
                    c.enclosing_method = owner
                    idx.calls_of_method[owner].append(c)

            for lv in idx.file_locals.get(path, []):
                if not lv.type_name:
                    continue
                owner = owner_of(lv.location.line)
                if owner:
                    idx.var_types.setdefault(owner, {}).setdefault(lv.name, lv.type_name)
