"""链路数据模型。所有语言适配器与输出层共用这一套结构。"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any


# 数据契约版本。破坏性变更升主版本，新增字段升次版本，详见 docs/schema.md。
SCHEMA_VERSION = "3.5"


def make_endpoint_id(http_method: str, path: str, handler: str) -> str:
    """生成接口稳定 id：HTTP 方法 + 路径 + 处理器限定名。

    只取 handler 限定名会在"同一方法映射多个路由"时撞车，必须把
    HTTP 方法与路径纳入哈希。
    """
    raw = f"{http_method.upper()}|{path}|{handler}"
    return hashlib.sha1(raw.encode()).hexdigest()[:12]


def make_node_id(endpoint_id: str, index: int, qualified_name: str) -> str:
    """生成链路节点稳定 id：接口 id + 节点序号 + 符号限定名。"""
    raw = f"{endpoint_id}|{index}|{qualified_name}"
    return hashlib.sha1(raw.encode()).hexdigest()[:12]


@dataclass
class Location:
    file: str
    line: int = 0
    column: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {"file": self.file, "line": self.line, "column": self.column}


@dataclass
class EntityRef:
    """节点级实体引用：方法签名或局部出现的实体类型。天然属于所在节点。

    `name` 是源码里写的简单名（`OrderReq`），`qualified_name` 是解析后的限定名
    （`com.example.admin.api.vo.OrderReq`）。真实项目里同名不同包的类
    很常见（实测有两个不同模块的 `OrderReqVo`），只靠 `name` 会把它们
    混成一个实体。解析不出来时 `qualified_name` 留空，宁可空也不错。
    """
    name: str
    role: str  # param | return | field | local
    generic_args: list[str] = field(default_factory=list)
    qualified_name: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "qualified_name": self.qualified_name,
            "role": self.role,
            "generic_args": self.generic_args,
        }


@dataclass
class TypeRef:
    """类型引用：源码里写的简单名 + 解析后的限定名。

    用于 `extends` / `implements` 这类位置。裸类名（`BaseEntity`）在跨包时无法
    定位到顶层 `entities[]` 的具体条目，实测有 344 个实体继承同一个 `BaseEntity`
    却全部关联不上，下游因此拿不到继承来的审计字段。
    """
    name: str
    qualified_name: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "qualified_name": self.qualified_name}


@dataclass
class ParamInfo:
    """方法参数的结构化描述。

    下游做输入面分析时，光有类型名不够：参数叫什么、从哪来（body/query/path）、
    带什么校验注解（@Valid/@NotNull）、是什么含义，都直接决定这个参数是不是
    攻击面。`source` 由参数注解推导，推导不出时一律 `unknown`，不猜。
    """
    name: str
    type: str
    # body | query | path | header | cookie | form | unknown
    source: str = "unknown"
    annotations: list[str] = field(default_factory=list)
    # 参数级说明：@Parameter(description) > @ApiParam(value)
    description: str = ""
    # @RequestParam(required=false) / 带 defaultValue 时为 false
    required: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "type": self.type,
            "source": self.source,
            "annotations": self.annotations,
            "description": self.description,
            "required": self.required,
        }


@dataclass
class FieldInfo:
    """类字段声明。"""
    name: str
    type: str
    annotations: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "type": self.type, "annotations": self.annotations}


@dataclass
class EntityDef:
    """实体类型定义，顶层 `entities[]` 里一条一个。

    为什么单独放顶层而不是挂在每个引用它的节点上：实测 2026 个实体被 6000 多处
    引用，逐处展开会把 JSON 撑爆。引用方用 `EntityRef.qualified_name` 回指这里。

    `fields` 只含**本类声明**的字段，父类字段不展开（父类用 `extends` 指路）。
    静态扫描无法确定父类是否在扫描范围内，静默合并会给出"字段不全"的假象。
    """
    qualified_name: str
    name: str
    package: str = ""
    kind: str = "class"  # class | interface | enum
    language: str = ""
    extends: list[str] = field(default_factory=list)
    # 与 extends 一一对应的解析结果；extends 保持源码裸名不变，下游按需取限定名
    extends_refs: list[TypeRef] = field(default_factory=list)
    implements: list[str] = field(default_factory=list)
    fields: list[FieldInfo] = field(default_factory=list)
    location: Location = field(default_factory=lambda: Location(""))

    def to_dict(self) -> dict[str, Any]:
        return {
            "qualified_name": self.qualified_name,
            "name": self.name,
            "package": self.package,
            "kind": self.kind,
            "language": self.language,
            "extends": self.extends,
            "extends_refs": [r.to_dict() for r in self.extends_refs],
            "implements": self.implements,
            "fields": [f.to_dict() for f in self.fields],
            "location": self.location.to_dict(),
        }


@dataclass
class EntitySummary:
    """链路级实体聚合：一个实体在整条链路里只出现一次。"""
    name: str
    roles: list[str] = field(default_factory=list)  # 该实体扮演过的全部角色，去重且排序
    generic_args: list[str] = field(default_factory=list)
    source_nodes: list[int] = field(default_factory=list)  # 出现过的节点下标，去重且排序
    at_endpoint: bool = False  # 是否也出现在接口声明处
    # 解析后的限定名，回指顶层 entities[]；解析不出时为空串
    qualified_name: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "qualified_name": self.qualified_name,
            "roles": self.roles,
            "generic_args": self.generic_args,
            "source_nodes": self.source_nodes,
            "at_endpoint": self.at_endpoint,
        }


@dataclass
class Symbol:
    """索引中的一个声明符号。"""
    kind: str  # class | interface | method | function | field | enum
    name: str
    qualified_name: str
    language: str
    location: Location
    declared_type: str = ""
    annotations: list[str] = field(default_factory=list)
    implements: list[str] = field(default_factory=list)
    extends: list[str] = field(default_factory=list)
    params: list[str] = field(default_factory=list)
    # 参数结构化详情（名字/类型/来源/注解/说明），与 params 并存：
    # params 保持"只有类型"的旧形状，消费方不必迁移
    param_details: list[ParamInfo] = field(default_factory=list)
    return_type: str = ""
    entities: list[EntityRef] = field(default_factory=list)
    # 声明上方的文档注释原文（Javadoc / docstring），已剥离 /** * */ 等包裹符
    doc: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "name": self.name,
            "qualified_name": self.qualified_name,
            "language": self.language,
            "location": self.location.to_dict(),
            "declared_type": self.declared_type,
            "annotations": self.annotations,
            "implements": self.implements,
            "extends": self.extends,
            "params": self.params,
            "param_details": [p.to_dict() for p in self.param_details],
            "return_type": self.return_type,
            "entities": [e.to_dict() for e in self.entities],
            "doc": self.doc,
        }


@dataclass
class CallSite:
    """一处调用表达式。"""
    receiver: str  # 变量名 / 类名 / 空串
    method: str
    location: Location
    enclosing_method: str = ""  # 所在方法 qualified_name

    def to_dict(self) -> dict[str, Any]:
        return {
            "receiver": self.receiver,
            "method": self.method,
            "location": self.location.to_dict(),
            "enclosing_method": self.enclosing_method,
        }


@dataclass
class LocalVar:
    """方法内的局部变量声明，用于接收者类型推断。

    `svc := &UserServiceImpl{}` / `service = UserService()` 这类写法不给变量
    标注类型，只能从初始化表达式反推；没有它，`svc.Find()` 就绑不到任何实现。
    """
    name: str
    type_name: str
    location: Location

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "type_name": self.type_name,
            "location": self.location.to_dict(),
        }


@dataclass
class Endpoint:
    """一个对外接口。

    语义字段（title / description / tags / auth / deprecated / hidden）是为下游
    分析准备的"接口自解释信息"：拿到 JSON 的人不必回读源码，就能知道这个接口
    干什么、归哪个业务分组、要什么权限、是否已废弃。
    """
    id: str
    http_method: str
    path: str
    handler_class: str
    handler_method: str
    language: str
    location: Location
    # 真实 HTTP 方法：`@RequestMapping` 不写 method 时 http_method 是 ANY，
    # 下游无法判断读还是写。这里按注解 method 参数或处理器方法名推断，
    # 并注明来源；http_method 与 id 一律不动，避免历史产物失效。
    http_method_effective: str = ""
    http_method_source: str = ""  # declared | annotation | handler_name | unknown
    annotations: list[str] = field(default_factory=list)
    # 类级注解（v3.5）：声明该接口的类上的注解名（不含 `@`）。类级注解在源码里
    # 同样修饰类内所有方法，此前只提炼成 tags 继承，其它一律没进 JSON（例如业务
    # 框架的 @Inner/@InnerAuth 这类自定义注解）。单独成字段而不并进 annotations：
    # annotations 自 v2.1 起契约是"方法上的注解名"，且"写在类上还是方法上"本身
    # 就是下游要判断的事实，不能靠合并抹掉来源层次。Go 无类级注解概念，恒为空数组。
    class_annotations: list[str] = field(default_factory=list)
    # 类级注解原始键值（v3.5），形状同 annotation_args，可被 CLI --no-annotation-args 关闭
    class_annotation_args: dict[str, dict[str, Any]] = field(default_factory=dict)
    entities: list[EntityRef] = field(default_factory=list)
    # 接口标题：@Operation.summary > @ApiOperation.value > 文档注释首行
    title: str = ""
    # 接口详细说明：@Operation.description > @ApiOperation.notes > 文档注释正文
    description: str = ""
    # 业务分组：类级/方法级 @Tag.name、@Api.tags
    tags: list[str] = field(default_factory=list)
    # 是否标注废弃（@Deprecated 或 @Operation(deprecated=true)）
    deprecated: bool = False
    # 是否在接口文档中隐藏（@Operation(hidden=true) / @ApiIgnore / @Hidden）
    hidden: bool = False
    # 权限要求，表达式原文按注解分别保留：[{"annotation": "PreAuthorize", "expr": "..."}]
    auth: list[dict[str, str]] = field(default_factory=list)
    # 注解原始键值：{注解名小写: {参数名: 值原文}}。字面量去引号，非字面量保留源码原文。
    # 可由 CLI --no-annotation-args 关闭（置空对象），其余语义字段不受影响。
    annotation_args: dict[str, dict[str, Any]] = field(default_factory=dict)
    # 同路由同处理器的重复定义（多模块重复实现 / 拷贝目录残留），主记录之外的其它源码位置
    duplicates: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "http_method": self.http_method,
            "http_method_effective": self.http_method_effective,
            "http_method_source": self.http_method_source,
            "path": self.path,
            "handler_class": self.handler_class,
            "handler_method": self.handler_method,
            "language": self.language,
            "location": self.location.to_dict(),
            "title": self.title,
            "description": self.description,
            "tags": self.tags,
            "deprecated": self.deprecated,
            "hidden": self.hidden,
            "auth": self.auth,
            "annotations": self.annotations,
            "annotation_args": self.annotation_args,
            "class_annotations": self.class_annotations,
            "class_annotation_args": self.class_annotation_args,
            "entities": [e.to_dict() for e in self.entities],
            "duplicates": self.duplicates,
        }


@dataclass
class ChainNode:
    """链路上的一层。"""
    layer: str  # endpoint | controller | service | service_impl | mapper | handler | unknown
    symbol: Symbol | None
    method_name: str
    location: Location | None = None
    note: str = ""
    parent: int | None = None  # 父节点在 nodes 中的索引，None 表示接口入口
    kind: str = "real"  # real | framework | cycle
    id: str = ""  # 稳定节点 id，由 resolver 生成

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "layer": self.layer,
            "kind": self.kind,
            "symbol": self.symbol.to_dict() if self.symbol else None,
            "method_name": self.method_name,
            "location": self.location.to_dict() if self.location else None,
            "note": self.note,
            "parent": self.parent,
        }


@dataclass
class Chain:
    """一条完整接口链路。"""
    endpoint: Endpoint
    nodes: list[ChainNode] = field(default_factory=list)
    entities: list[EntitySummary] = field(default_factory=list)  # 接口级聚合，一实体一条
    warnings: list[str] = field(default_factory=list)
    resolved_depth: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "endpoint": self.endpoint.to_dict(),
            "nodes": [n.to_dict() for n in self.nodes],
            "entities": [e.to_dict() for e in self.entities],
            "warnings": self.warnings,
            "resolved_depth": self.resolved_depth,
        }


@dataclass
class ScanStats:
    files_scanned: int = 0
    files_failed: int = 0
    symbols_indexed: int = 0
    endpoints_found: int = 0
    chains_built: int = 0
    languages: dict[str, int] = field(default_factory=dict)
    # 被跳过的备份/拷贝目录（相对路径），让使用方知道哪些代码没扫
    ignored_dirs: list[str] = field(default_factory=list)
    # 按 (http_method, path, handler_class) 合并掉的重复接口记录数
    endpoints_merged: int = 0
    # 自动模式下因 grammar 未安装而未启用的语言（显式指定语言时缺 grammar 会直接报错）
    unavailable_languages: list[str] = field(default_factory=list)
    # 顶层 entities[] 的条目数
    entities_indexed: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "files_scanned": self.files_scanned,
            "files_failed": self.files_failed,
            "symbols_indexed": self.symbols_indexed,
            "endpoints_found": self.endpoints_found,
            "chains_built": self.chains_built,
            "languages": self.languages,
            "ignored_dirs": self.ignored_dirs,
            "endpoints_merged": self.endpoints_merged,
            "unavailable_languages": self.unavailable_languages,
            "entities_indexed": self.entities_indexed,
        }


@dataclass
class ScanResult:
    project_root: str
    chains: list[Chain] = field(default_factory=list)
    # 顶层实体定义清单：全项目一份，节点/链路里的 EntityRef 用 qualified_name 回指
    entities: list[EntityDef] = field(default_factory=list)
    stats: ScanStats = field(default_factory=ScanStats)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "project_root": self.project_root,
            "chains": [c.to_dict() for c in self.chains],
            "entities": [e.to_dict() for e in self.entities],
            "stats": self.stats.to_dict(),
        }
