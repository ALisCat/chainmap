"""链路解析器：从接口入口递归下钻，构建完整数据链路。

停止条件：到达 Mapper/Repository 层、无匹配实现、或达到最大深度。
循环调用用 visited 集合截断。
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from ..models import Chain, ChainNode, Endpoint, EntityRef, EntitySummary, Symbol, make_node_id
from .adapter import LanguageAdapter
from .indexer import Index

# 数据载体所在包的标识：这些类里的 get/set 不是业务下游调用
DATA_PKG_HINTS = (
    ".dto.", ".entity.", ".vo.", ".param.", ".po.", ".bo.",
    ".model.", ".domain.", ".enums.", ".query.",
)
# 类名后缀兜底：包名不规范时用命名约定判断
DATA_CLASS_SUFFIX = re.compile(r"(Vo|VO|Dto|DTO|Entity|Param|Query|Po|PO|Bean|Model|Info)$")
ACCESSOR_NAME = re.compile(r"^(get|set|is)[A-Z0-9_]")
# 工具类所在的包。这些包里的类即使名字里带 Api/Client/Store，通常也只是工具，
# 不是业务分层。典型误报：腾讯云 SDK 的 `im.util.TLSSigAPIv2`——"APIv2" 在
# 大小写不敏感匹配下命中了 `Api`，一旦进链路就把真实依赖挤到后面。
UTIL_PKG_HINTS = (".util.", ".utils.", ".helper.", ".helpers.")
# 工具包里仍然算组件的强后缀：`common.mybatis.util.MultiLanguageService` 位于
# util 包，但它就是业务分层的一环（多语言写库），不能跟着一起排除。
STRONG_COMPONENT_NAME = re.compile(
    r"(Service|ServiceImpl|Impl|Mapper|Repository|Dao|Feign|"
    r"Controller|Facade|Gateway)$"
)
# 后端分层组件的命名特征。不在这个集合里的类（POJO、工具类、第三方库）
# 不参与链路——审计关心的是业务分层调用，不是属性读写和工具方法。
COMPONENT_NAME = re.compile(
    r"(Service|Impl|Mapper|Repository|Repo|Dao|Feign|Client|Manager|"
    r"Handler|Controller|Api|Facade|Gateway|Biz|Provider|Store|Interceptor|Aspect|Endpoint)",
    # Go 的"类"是包目录，命名习惯是小写 snake_case（`service/tag_service`、
    # `routers/api/v1`）。只认 PascalCase 会让 Go 项目的链路全部断在入口，
    # 深度恒为 1——而链路正是这个工具的主要产出。
    re.IGNORECASE,
)


@dataclass
class ResolveConfig:
    max_depth: int = 12
    stop_layers: tuple[str, ...] = ("mapper",)


class Resolver:
    def __init__(self, index: Index, adapters: dict[str, LanguageAdapter], config: ResolveConfig | None = None):
        self.index = index
        self.adapters = adapters
        self.config = config or ResolveConfig()

    def build_all(self) -> list[Chain]:
        return [self.build_chain(ep) for ep in self.index.endpoints]

    def build_chain(self, ep: Endpoint) -> Chain:
        chain = Chain(endpoint=ep)
        # 接口声明处的实体：at_endpoint=True，source_nodes 为空
        self._merge_entities(chain, ep.entities, node_idx=None, at_endpoint=True)

        entry = self._find_entry_symbol(ep)
        root_node = ChainNode(
            layer="controller", symbol=entry, method_name=ep.handler_method,
            location=ep.location,
        )
        chain.nodes.append(root_node)
        if entry:
            self._merge_entities(chain, entry.entities, node_idx=0)

        visited: set[str] = set()
        if entry:
            visited.add(entry.qualified_name)
            self._walk(entry, chain, visited, depth=1, parent_idx=0)
        else:
            chain.warnings.append("未找到入口方法声明，仅输出接口元数据")

        # 补全节点稳定 id：接口 id + 索引 + 符号限定名（占位节点用显示名兜底）
        for idx, node in enumerate(chain.nodes):
            qname = node.symbol.qualified_name if node.symbol else node.method_name
            node.id = make_node_id(ep.id, idx, qname)

        chain.resolved_depth = len(chain.nodes)
        # 聚合字段排序，保证输出稳定可比
        for e in chain.entities:
            e.roles.sort()
            e.generic_args.sort()
            e.source_nodes.sort()
        return chain

    def _find_entry_symbol(self, ep: Endpoint) -> Symbol | None:
        candidates = self.index.methods_by_name.get(ep.handler_method, [])
        if not candidates:
            return None
        cls = ep.handler_class
        tail = cls.split(".")[-1]
        for m in candidates:
            if m.name != ep.handler_method:
                continue
            qn = m.qualified_name
            owner = qn.rsplit(".", 1)[0] if "." in qn else ""
            # 三种等价写法都要认：Java 的包名、Go 的目录路径（`routers/api/v1`）、
            # 以及 limits 用别名注册时的短包名（`v1.GetTags` → `v1`）。
            if owner == cls or owner == tail or owner.split("/")[-1] == tail:
                return m
        return candidates[0]

    def _walk(
        self, current: Symbol, chain: Chain, visited: set[str], depth: int, parent_idx: int
    ) -> None:
        if depth > self.config.max_depth:
            chain.warnings.append(f"达到最大深度 {self.config.max_depth}，链路截断")
            return
        layer = self._layer_of(current)
        if layer in self.config.stop_layers:
            return

        calls = self.index.calls_of_method.get(current.qualified_name, [])
        if not calls:
            return

        for call in calls:
            resolved = self._resolve_call(call, current)
            if not resolved:
                continue
            for target, synthetic in resolved:
                # 只跟随后端分层组件：数据载体、工具类、第三方库不进链路
                if not self._is_component_class(target.qualified_name):
                    continue
                # 数据载体（DTO/VO/Entity/Param）的 getter/setter 不是业务下游调用
                if synthetic:
                    if self._is_data_class(target.qualified_name):
                        continue
                elif self._is_data_accessor(target):
                    continue
                tlayer = self._layer_of(target)
                if tlayer == "unknown":
                    tlayer = self._guess_layer_by_name(target.name)
                if synthetic:
                    # 方法在框架层（源码外），仅记录实现类占位
                    already = any(
                        n.symbol and n.symbol.qualified_name == target.qualified_name
                        and n.kind == "framework"
                        for n in chain.nodes
                    )
                    if not already:
                        idx = len(chain.nodes)
                        chain.nodes.append(ChainNode(
                            layer=tlayer, symbol=target,
                            method_name=f"{call.method}() [框架方法]",
                            location=target.location, note="源码外，链路终点", parent=parent_idx,
                            kind="framework",
                        ))
                        self._merge_entities(chain, target.entities, idx)
                    continue
                if tlayer in self.config.stop_layers:
                    already = any(
                        n.symbol and n.symbol.qualified_name == target.qualified_name
                        for n in chain.nodes
                    )
                    if not already:
                        idx = len(chain.nodes)
                        chain.nodes.append(ChainNode(
                            layer=tlayer, symbol=target, method_name=target.name,
                            location=target.location, note="链路终点", parent=parent_idx,
                        ))
                        self._merge_entities(chain, target.entities, idx)
                    continue
                if target.qualified_name in visited:
                    # 循环引用：标记一个 cycle 节点并终止该分支（不再递归，避免爆炸）
                    already = any(
                        n.kind == "cycle" and n.method_name == target.name
                        and n.parent == parent_idx for n in chain.nodes
                    )
                    if not already:
                        chain.nodes.append(ChainNode(
                            layer=tlayer, symbol=target, method_name=target.name,
                            location=target.location, note="循环引用，已截断", parent=parent_idx,
                            kind="cycle",
                        ))
                    continue
                # 同一父节点下同一符号只保留一次（多模块同名类会造成重复兄弟）
                if self._already_added(chain, parent_idx, target):
                    continue
                visited.add(target.qualified_name)
                new_idx = len(chain.nodes)
                chain.nodes.append(ChainNode(
                    layer=tlayer, symbol=target, method_name=target.name,
                    location=target.location, parent=parent_idx,
                ))
                self._merge_entities(chain, target.entities, new_idx)
                self._walk(target, chain, visited, depth + 1, new_idx)

    @staticmethod
    def _already_added(chain: Chain, parent_idx: int | None, target: Symbol) -> bool:
        """同一父节点下是否已有该目标。

        多模块项目里同名同包的类会有多份符号（qname 相同但来自不同模块），
        以及拷贝目录造成的同 file:line 重复；两者都应合并成一个兄弟节点。
        """
        loc = target.location
        target_cls = Resolver._owner_class(target.qualified_name)
        for n in chain.nodes:
            if n.parent != parent_idx or n.symbol is None:
                continue
            if n.symbol.qualified_name == target.qualified_name:
                return True
            if loc and n.location and n.location.file == loc.file and n.location.line == loc.line:
                return True
            # 跨模块的同名类：包名不同但类名+方法名相同，且源码文件名相同，
            # 视为同一份代码的多模块副本，只保留一个节点。
            if (
                loc and n.location and target_cls
                and Resolver._owner_class(n.symbol.qualified_name) == target_cls
                and n.method_name == target.name
                and n.location.file.rsplit("/", 1)[-1] == loc.file.rsplit("/", 1)[-1]
            ):
                return True
        return False

    def _resolve_call(self, call, current: Symbol) -> list[tuple[Symbol, bool]]:
        """把一次调用精确解析到目标方法。

        返回 (symbol, synthetic)；synthetic=True 表示方法在框架层（源码外），
        仅以实现类占位。原则：宁可漏报不可误报——真实项目里 getById/info
        这类通用方法名在几十上百个类中重复，全局同名兜底会造成链路爆炸。
        """
        results: list[tuple[Symbol, bool]] = []
        receiver = call.receiver.strip()
        # 跳过工具类和字面量调用（StringUtils / R / "xxx" 等）
        if self._is_utility_receiver(receiver):
            return []

        # 1. 字段名映射 → 声明类型 → 实现类 → 方法（精确绑定）
        field_type = self._field_type(receiver, current) if receiver else ""
        if field_type:
            tname = self._bare_type_name(field_type)
            impls = self.index.impls_of.get(tname, [])
            candidates = impls if impls else self.index.types_by_name.get(tname, [])
            methods = self.index.methods_by_name.get(call.method, [])
            for t in candidates:
                for m in methods:
                    if m.qualified_name.startswith(t.qualified_name + "."):
                        results.append((m, False))
            if results:
                return self._dedup_resolved(results)[:3]
            # 方法不在源码中（继承框架父类），用实现类占位
            if candidates:
                return [(candidates[0], True)]

        # 2. 无 receiver 的本类内部私有方法调用（限定在当前类作用域）
        if not receiver:
            owner = current.qualified_name
            for m in self.index.methods_by_name.get(call.method, []):
                if m.qualified_name.startswith(owner + "."):
                    results.append((m, False))
            return self._dedup_resolved(results)[:3]

        # 3. 解析不到就放弃，不做全局同名兜底
        return []

    @staticmethod
    def _dedup_resolved(items: list[tuple[Symbol, bool]]) -> list[tuple[Symbol, bool]]:
        seen: set[str] = set()
        out: list[tuple[Symbol, bool]] = []
        for s, synthetic in items:
            if s.qualified_name not in seen:
                seen.add(s.qualified_name)
                out.append((s, synthetic))
        return out

    @staticmethod
    def _owner_class(qname: str) -> str:
        """从限定的方法/类名里取出所属类名。

        方法符号形如 net.a.UserServiceImpl.find → 取 UserServiceImpl；
        类符号（占位节点）形如 net.a.UserServiceImpl → 直接取末段。
        """
        parts = [p for p in qname.split(".") if p]
        if not parts:
            return ""
        if len(parts) >= 2 and parts[-2][:1].isupper():
            return parts[-2]
        return parts[-1]

    @classmethod
    def _is_component_class(cls, qname: str) -> bool:
        """所属类是否像后端分层组件（Service/Mapper/Controller/Feign 等）。

        链路分析只关心业务分层之间的调用；POJO 的访问器、工具方法、第三方
        库调用即使解析成功也不该成为链路节点——它们会把真实依赖淹掉。
        """
        owner = cls._owner_class(qname)
        is_go = "/" in qname
        # 工具包里的类只认强分层后缀。Go 的"类"是包路径，不做这条排除：
        # `service/tag_service` 与 `common/utils` 都靠包名判定，误伤面更大。
        if not is_go and any(h in qname.lower() for h in UTIL_PKG_HINTS):
            return bool(STRONG_COMPONENT_NAME.search(owner))
        if COMPONENT_NAME.search(owner):
            return True
        # Go 的"类"是包目录，分层语义在包名里而不是类型名里：
        # `service/tag_service.Tag.GetAll` 的属主是 `Tag`，光看它什么也看不出来。
        if is_go:
            return bool(COMPONENT_NAME.search(qname.rsplit(".", 1)[0]))
        return False

    @classmethod
    def _is_data_class(cls, qname: str) -> bool:
        """类是否是数据载体（DTO/VO/Entity/Param 等），用于过滤占位节点。"""
        low = qname.lower()
        if any(h in low for h in DATA_PKG_HINTS):
            return True
        return bool(DATA_CLASS_SUFFIX.search(cls._owner_class(qname)))

    @classmethod
    def _is_data_accessor(cls, symbol: Symbol) -> bool:
        """是否是数据载体的 getter/setter。

        大项目里这类方法占链路节点的一半以上，但只是属性读写、
        不是业务下游调用，画进链路只会让深度虚高、掩盖真实依赖。
        """
        if not ACCESSOR_NAME.match(symbol.name):
            return False
        return cls._is_data_class(symbol.qualified_name)

    @staticmethod
    def _is_utility_receiver(receiver: str) -> bool:
        if not receiver:
            return False
        # 字符串/数字字面量
        if receiver[0] in ('"', "'") or receiver[:1].isdigit():
            return True
        # 常见工具类/常量类首字母大写但非本项目类型名（未解析到类型时跳过）
        utility_prefixes = (
            "string", "object", "collection", "list", "map", "date", "json",
            "assert", "log", "logger", "system", "thread", "optional", "stream",
        )
        return receiver.split(".")[0].lower() in utility_prefixes

    @staticmethod
    def _dedup_symbols(symbols: list[Symbol]) -> list[Symbol]:
        seen: set[str] = set()
        out: list[Symbol] = []
        for s in symbols:
            if s.qualified_name not in seen:
                seen.add(s.qualified_name)
                out.append(s)
        return out

    @staticmethod
    def _bare_type_name(t: str) -> str:
        """把声明类型收敛成裸类名：`api.Foo<a.B>` → `Foo`。

        字段声明的泛型实参对"找到实现类"毫无意义，但会破坏按类名查表：
        `private AuthService<HttpServletRequest> authService;` 若不剥，
        `AuthService` 既不在 `impls_of` 也不在 `types_by_name` 里，调用链直接断。
        """
        return t.split("<", 1)[0].split(".")[-1].strip()

    def _field_type(self, receiver: str, current: Symbol) -> str:
        # 去掉 this. / s. 等前缀，取最后一段变量名
        name = receiver.split(".")[-1]
        # 0. 当前方法的局部变量优先（svc := &Impl{} / service = Impl()）
        local = self.index.var_types.get(current.qualified_name, {}).get(name)
        if local:
            return local
        fields = self.index.fields_by_name.get(name, [])
        if not fields:
            return ""
        # 优先取当前方法同文件的字段（避免跨类同名字段错配）
        current_file = current.location.file if current.location else ""
        for f in fields:
            if f.location and f.location.file == current_file and f.declared_type:
                return f.declared_type
        # 其次取唯一候选
        if len(fields) == 1:
            return fields[0].declared_type
        # 多个同名且无同文件命中：类型一致才算可靠，否则放弃
        types = {f.declared_type for f in fields if f.declared_type}
        return types.pop() if len(types) == 1 else ""

    @staticmethod
    def _layer_of(symbol: Symbol) -> str:
        low = symbol.name.lower()
        qlow = symbol.qualified_name.lower()
        dtype = symbol.declared_type.lower()
        probe = qlow + " " + dtype
        anns = {a.lower() for a in symbol.annotations}
        from ..adapters.java import HTTP_ANNOTATIONS
        # 远程调用客户端（Feign / RestTemplate 封装）先于 controller 判定，
        # 它们的方法常带 @PostMapping 之类注解，但不是本服务的对外入口。
        if "feign" in probe or "client" in probe:
            return "client"
        if anns & HTTP_ANNOTATIONS or anns & {"controller", "restcontroller"}:
            return "controller"
        if any(x in probe for x in ("mapper", "repository", "repo", "dao")):
            return "mapper"
        if "impl" in probe:
            return "service_impl"
        if "service" in probe or "service" in low:
            return "service"
        if "handler" in probe or "handler" in low:
            return "controller"
        return "unknown"

    @staticmethod
    def _guess_layer_by_name(name: str) -> str:
        low = name.lower()
        if any(x in low for x in ("mapper", "repo", "repository", "dao")):
            return "mapper"
        if "service" in low:
            return "service_impl" if "impl" in low else "service"
        if any(x in low for x in ("find", "select", "get", "query", "list")):
            return "service"
        return "handler"

    @staticmethod
    def _merge_entities(
        chain: Chain, entities: list[EntityRef], node_idx: int | None, at_endpoint: bool = False
    ) -> None:
        """把节点级实体引用合并进链路级聚合，一个实体名只保留一条。

        合并规则：roles / generic_args / source_nodes 取并集；at_endpoint 取或。
        这样"一个实体在多个地方使用"用数组完整表达，而不是重复多行。
        """
        by_name: dict[str, EntitySummary] = {s.name: s for s in chain.entities}
        for e in entities:
            summary = by_name.get(e.name)
            if summary is None:
                summary = EntitySummary(name=e.name)
                chain.entities.append(summary)
                by_name[e.name] = summary
            if e.role not in summary.roles:
                summary.roles.append(e.role)
            for arg in e.generic_args:
                if arg not in summary.generic_args:
                    summary.generic_args.append(arg)
            if node_idx is not None and node_idx not in summary.source_nodes:
                summary.source_nodes.append(node_idx)
            if at_endpoint:
                summary.at_endpoint = True
