"""语言适配器抽象基类。

每个语言适配器负责：把 tree-sitter 的 AST 翻译成统一的 Symbol / Endpoint / CallSite。
新增语言只需实现本接口并在 registry 注册，核心引擎无需改动。
"""
from __future__ import annotations

import re
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Iterable

from tree_sitter import Language, Node, Parser, Query, QueryCursor

from ..models import (
    CallSite, Endpoint, EntityDef, EntityRef, LocalVar, Location, Symbol,
)

# 路径模板里的参数名，三种主流写法：Spring/Go 的 `{id}`、Express/Nest 的 `:id`、
# Flask/Django 的 `<int:id>`。`{id:\\d+}` 这类带正则的占位符只取名字部分。
_PATH_BRACE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)(?::[^{}]*)?\}")
_PATH_COLON = re.compile(r"(?<![A-Za-z0-9_]):([A-Za-z_][A-Za-z0-9_]*)")
_PATH_ANGLE = re.compile(r"<(?:[^<>:]+:)?([A-Za-z_][A-Za-z0-9_]*)>")


def path_param_names(template: str) -> list[str]:
    """从路径模板取参数名，按出现顺序去重。

    这是"参数来源"里最可靠的一条：路径模板写死的参数不可能是 body 或 query。
    参数上没有任何框架注解时，先拿它判定，比按类型猜安全。
    """
    names: list[str] = []
    for pat in (_PATH_BRACE, _PATH_ANGLE, _PATH_COLON):
        for m in pat.finditer(template or ""):
            name = m.group(1)
            if name and name not in names:
                names.append(name)
    return names


def clean_doc(raw: str) -> str:
    """把注释原文洗成正文：去掉 `/** */`、`/* */`、`//` 外壳与行首星号。

    四种语言的注释写法不同（Javadoc、Go 行注释、Python 三引号、TS 块注释），
    但洗完之后的正文形状一致，`Symbol.doc` 才能跨语言直接比对与检索。
    """
    raw = (raw or "").strip()
    if raw.startswith("/**"):
        raw = raw[3:]
    elif raw.startswith("/*"):
        raw = raw[2:]
    elif raw.startswith("//"):
        raw = raw[2:]
    if raw.endswith("*/"):
        raw = raw[:-2]
    lines: list[str] = []
    for line in raw.splitlines():
        line = line.strip()
        if line.startswith("*"):
            line = line[1:].strip()
        lines.append(line)
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines)


def doc_body(doc: str) -> list[str]:
    """取注释正文行，丢掉 `@param` 这类标签行。

    `title` 取第一行、`description` 取其余行，标签行留给 `Symbol.doc` 原文。
    Go 与 Java 的传统不同（Go 用 `Deprecated:` 而不是 `@deprecated`），
    但两者都不该混进 description，所以按"以 @ 开头"过滤即可。
    """
    return [
        ln.strip() for ln in (doc or "").splitlines()
        if ln.strip() and not ln.strip().startswith("@")
    ]



class LanguageAdapter(ABC):
    name: str = "base"
    extensions: tuple[str, ...] = ()
    route_annotations: tuple[str, ...] = ()
    # 是否把注解全量键值写进 endpoint.annotation_args。关掉可显著减小产出体积，
    # 但 title/description/tags/auth 等已提炼的语义字段不受影响。
    emit_annotation_args: bool = True

    def __init__(self) -> None:
        self._language: Language | None = None
        self._parser: Parser | None = None
        self._queries: dict[str, Query] = {}

    # --- 生命周期 ---
    @abstractmethod
    def make_language(self) -> Language:
        """返回该语言的 tree-sitter Language 对象。"""
        raise NotImplementedError

    def setup(self) -> None:
        self._language = self.make_language()
        self._parser = Parser(self._language)
        for key, src in self.queries().items():
            self._queries[key] = Query(self._language, src)

    @abstractmethod
    def queries(self) -> dict[str, str]:
        """返回命名 query 字典。"""
        raise NotImplementedError

    def parse(self, source: bytes) -> Node:
        assert self._parser is not None, "adapter.setup() 未调用"
        return self._parser.parse(source).root_node

    def captures(self, node: Node, query_name: str) -> dict[str, list[Node]]:
        """执行命名 query，并按源码位置排序返回。

        tree-sitter 的 `QueryCursor.captures()` **不保证匹配顺序**：实测同一个文件
        连续提取三次，产出的类顺序各不相同。这会让"同一份源码扫两次得到不同
        JSON"——对要喂给下游工具的数据契约是致命的（实体去重保留哪一份、链路
        同层节点的先后都会随机漂移）。统一按 (start_byte, end_byte) 排序消除它。
        """
        q = self._queries[query_name]
        caps = QueryCursor(q).captures(node)
        for nodes in caps.values():
            nodes.sort(key=lambda n: (n.start_byte, n.end_byte))
        return caps

    # --- 提取接口 ---
    @abstractmethod
    def extract_endpoints(
        self, root: Node, source: bytes, rel_path: str, package: str = ""
    ) -> list[Endpoint]:
        raise NotImplementedError

    # --- 提取符号 ---
    @abstractmethod
    def extract_symbols(
        self, root: Node, source: bytes, rel_path: str, package: str = ""
    ) -> list[Symbol]:
        raise NotImplementedError

    # --- 提取调用点 ---
    @abstractmethod
    def extract_calls(
        self, root: Node, source: bytes, rel_path: str, package: str = ""
    ) -> list[CallSite]:
        raise NotImplementedError

    # --- 提取局部变量类型 ---
    def extract_locals(
        self, root: Node, source: bytes, rel_path: str, package: str = ""
    ) -> list[LocalVar]:
        """提取方法内的局部变量声明（名字 + 推断出的类型 + 位置）。

        `svc := &Impl{}`、`service = Impl()` 这类写法不给变量标注类型，只能
        从初始化表达式反推。没有它，`svc.Find()` 就绑定不到任何实现类。
        核心引擎按位置把它们归属到所在方法，并优先于字段做接收者类型解析。
        不实现时返回空列表，引擎退回类字段解析。
        """
        return []

    # --- 扫描完成后的跨文件修正 ---
    def finalize(self, endpoints: list[Endpoint]) -> list[Endpoint]:
        """全部文件扫描完成后，允许适配器重写接口列表（默认原样返回）。

        有些语言的接口信息不在注册处，而在别处的调用点上：Go 的 gin 把路由前缀
        交给调用方（`articles.ArticlesRegister(v1.Group("/articles"))`），只看
        `router.GET("/:slug")` 这一行只能拿到 `/:slug`，整条路径是错的。
        这类信息必须等所有文件都解析完才能算，所以在收尾阶段统一处理。
        """
        return endpoints

    # --- 公共路径工具 ---
    @staticmethod
    def join_path(base: str, sub: str) -> str:
        """把路由组前缀与相对路径拼成一条规范化路径。

        - 空相对路径（`router.POST("")`）不该产出尾斜杠；
        - 缺前导斜杠的路径要补，保证所有 path 以 `/` 开头；
        - `${...}` 占位符开头的路径原样保留，前缀可能来自配置而非路由。
        """
        base = (base or "").strip()
        sub = (sub or "").strip()
        if not sub:
            merged = base.rstrip("/") or "/"
        elif not base:
            merged = sub
        else:
            merged = base.rstrip("/") + "/" + sub.lstrip("/")
        if merged.startswith("/") or merged.startswith("${"):
            return merged
        return "/" + merged

    # --- 提取实体定义 ---
    def extract_entities(
        self, root: Node, source: bytes, rel_path: str, package: str = ""
    ) -> list[EntityDef]:
        """提取类/接口/枚举定义及其字段，供顶层 `entities[]` 使用。

        与 `extract_symbols` 分开是因为 Symbol 会被复制进每个链路节点，无法承载
        字段（体积按引用次数放大）；实体定义全项目只产出一份。
        不实现时返回空列表，`entities[]` 为空，其余字段不受影响。
        """
        return []

    # --- 公共工具 ---
    @staticmethod
    def walk(node: Node):
        """深度优先遍历 AST，产出所有节点（含自身）。"""
        yield node
        for child in node.children:
            yield from LanguageAdapter.walk(child)

    @staticmethod
    def first_of_type(node: Node, types: tuple[str, ...]) -> Node | None:
        """在子树里找第一个指定类型的节点。"""
        for n in LanguageAdapter.walk(node):
            if n.type in types:
                return n
        return None

    @staticmethod
    def text(node: Node, source: bytes) -> str:
        return source[node.start_byte : node.end_byte].decode("utf-8", errors="replace")

    @staticmethod
    def loc(node: Node, rel_path: str) -> Location:
        return Location(file=rel_path, line=node.start_point[0] + 1, column=node.start_point[1] + 1)

    def unwrap_string(self, node: Node, source: bytes) -> str:
        """从字符串字面量节点中取出内容，兼容各 grammar 的 string 结构。"""
        raw = self.text(node, source).strip()
        # 去掉首尾引号
        if len(raw) >= 2 and raw[0] in ('"', "'", "`") and raw[-1] == raw[0]:
            return raw[1:-1]
        # Python tree-sitter 把内容拆成 string_content 子节点
        for child in node.children:
            if child.type in ("string_content", "string_fragment"):
                return self.text(child, source)
        return raw

    def supports(self, path: str | Path) -> bool:
        return str(path).endswith(self.extensions)

    def layer_hint(self, name: str, annotations: Iterable[str], symbols_by_name: dict) -> str:
        """基于命名与注解推测链路层级。基类默认实现，子类可覆盖。"""
        anns = {a.lower() for a in annotations}
        low = name.lower()
        if "controller" in anns or any(x in low for x in ("controller", "handler", "resource")):
            return "controller"
        if "service" in anns or "serviceimpl" in low:
            return "service_impl" if "impl" in low else "service"
        if any(x in low for x in ("mapper", "repository", "dao", "repo")):
            return "mapper"
        return "unknown"
