"""Go 适配器。

接口发现：http.HandleFunc / gin.Engine.GET/POST / echo.GET 等路由注册
实现绑定：interface 方法集 + struct 方法名匹配（Go 的隐式实现）
"""
from __future__ import annotations

import re
from dataclasses import replace

from tree_sitter import Language, Node

import tree_sitter_go as tsg

from ..core.adapter import LanguageAdapter, clean_doc, doc_body
from ..models import (
    CallSite, Endpoint, EntityDef, EntityRef, FieldInfo, LocalVar, Location,
    ParamInfo, Symbol, make_endpoint_id,
)

ROUTE_METHODS = {
    "get", "post", "put", "delete", "patch", "handle", "handlefunc",
    "route", "any",
}

# 请求输入的取法 → `ParamInfo.source`。Go 的参数上没有注解，来源信息全在函数体
# 里"从哪读"：`c.Param` 读路径、`c.Query` 读查询串、`ShouldBindJSON` 读 body。
# 表里没有的取法一律不记录 —— 宁可漏，不可猜错来源让下游误判攻击面。
GO_INPUT_SOURCES = {
    # path
    "param": "path", "pathvalue": "path", "vars": "path",
    # query
    "query": "query", "defaultquery": "query", "getquery": "query",
    "queryarray": "query", "queryvalues": "query",
    "shouldbindquery": "query", "bindquery": "query",
    # form
    "postform": "form", "defaultpostform": "form", "getpostform": "form",
    "formvalue": "form", "postformvalue": "form", "getpostformarray": "form",
    "formfile": "form", "multipartform": "form", "parseform": "form",
    # body
    "bindjson": "body", "shouldbindjson": "body",
    "bindxml": "body", "shouldbindxml": "body",
    "bind": "body", "shouldbind": "body", "shouldbindbodywith": "body",
    "getrawdata": "body",
    # header / cookie
    "getheader": "header", "header": "header",
    "cookie": "cookie",
}

# 这些取法的参数是"目标变量"（`ShouldBindJSON(&req)`），类型要从变量声明回查
GO_BINDING_KINDS = {"body"}

# swaggo 注解：gin 生态的事实标准，一个 handler 的对外契约全写在注释里。
#   @Summary Get Auth
#   @Description 用账号密码换取 token
#   @Tags auth,public
#   @Param username query string true "用户名"
# 与函数体推断相比，这里是**声明的契约**（`c.PostForm` 只是实现细节），
# 冲突时以声明为准。
_SWAG_LINE = re.compile(r"^@(\w+)\s*(.*)$")
# `@Param name location type required "desc" attr1 attr2`
_SWAG_PARAM = re.compile(
    r'^(\S+)\s+(\S+)\s+(\S+)\s+(true|false)\s*("([^"]*)")?(.*)$'
)
# swaggo 的 location → `ParamInfo.source`。`body` 在 swag 里也写作 `body`，
# `formData` 才是表单；不认识的位置留 unknown，不套用函数体推断的结果——
# 契约声明的来源与实现读取的位置不一致时，下游要知道两者都不可靠。
SWAG_PARAM_SOURCE = {
    "query": "query", "path": "path", "header": "header",
    "body": "body", "formdata": "form", "cookie": "cookie",
}


def _pkg_tail(pkg: str) -> str:
    """包路径末段。

    scanner 给 Go 的 `package` 是目录相对路径（`routers/api`），而
    `imports` 解析出来的是包名末段（`api`）。语义表要用两者都能对上的键，
    否则注册处永远查不到处理器在自己的文件里写了什么。
    """
    return (pkg or "").rsplit("/", 1)[-1]


def swag_annotations(doc: str) -> dict[str, list[str]]:
    """把 swaggo 注解按 `@Key` 分组，保留出现顺序与多行值。

    只做逐行取值，不递归展开 `@Param`/`@Success` 的字段级语义——
    那属于参数表与响应体，调用方各自处理。同一 key 可能多行
    （`@Description` 续行、多个 `@Param`），所以值是列表。
    """
    out: dict[str, list[str]] = {}
    for raw in (doc or "").splitlines():
        m = _SWAG_LINE.match(raw.strip())
        if not m:
            continue
        out.setdefault(m.group(1), []).append(m.group(2).strip())
    return out


def parse_swag_param(line: str) -> tuple[str, str, str, bool, str, list[str]] | None:
    """解析一行 `@Param`，返回 (名字, location, 类型, 必填, 说明, 其余属性)。

    其余属性原样收集（`enums(A,B)`、`minimum(1)`、`default(10)`），它们是
    下游做参数校验分析要用的约束，不该丢。字段顺序固定，缺项就解析失败——
    宁可少一条参数，也不把残缺的声明当成有效契约。
    """
    m = _SWAG_PARAM.match(line.strip())
    if not m:
        return None
    name, loc, ptype, required, _quoted, desc, tail = m.groups()
    attrs = [a for a in (tail or "").split() if a]
    return name, loc, ptype, required == "true", desc or "", attrs

# 鉴权中间件的命名特征。Go 没有注解声明"这个路由需要登录"，只能从
# `r.Group("/admin", AuthMiddleware())` / `r.Use(JWTAuth())` 的中间件名反推。
# 刻意只在名字带鉴权语义时才记进 auth：日志、限流、跨域中间件不是访问控制，
# 混进去会让下游以为接口有鉴权。
AUTH_MIDDLEWARE = re.compile(
    r"(auth|jwt|token|perm|role|login|session|security|acl|guard|sign|verif)",
    re.IGNORECASE,
)


class GoAdapter(LanguageAdapter):
    name = "go"
    extensions = (".go",)
    route_annotations = tuple(sorted(ROUTE_METHODS))

    def __init__(self) -> None:
        super().__init__()
        # 跨文件路由前缀解析的中间状态：注册处只拿到相对路径，
        # 前缀写在调用方，必须等全部文件解析完再回填（见 finalize）。
        self._group_chains: dict[tuple[str, str], dict[str, tuple[str, str]]] = {}
        self._router_params: dict[tuple[str, str], str] = {}
        self._call_graph: list[tuple[tuple[str, str], str, str, int]] = []
        self._route_sites: list[tuple[tuple[str, str], str, str, Endpoint]] = []
        # (包名, 函数名) → 语义。注册处与处理器常在不同文件/包，
        # 语义必须全局可查，否则跨包注册的接口标题全空。
        self._func_sem: dict[tuple[str, str], dict] = {}
        # 文件 → (变量名 → 该路由组挂的中间件)。鉴权和路径前缀一样写在
        # 上层 Group/Use 上，只在注册函数内部看 `router` 什么都看不到。
        self._guards_by_file: dict[str, dict[str, list[str]]] = {}

    def make_language(self) -> Language:
        return Language(tsg.language())

    def queries(self) -> dict[str, str]:
        return {
            "func": "(function_declaration) @f",
            "method": "(method_declaration) @m",
            "typespec": "(type_spec) @t",
            "call": "(call_expression) @c",
            "string": "(interpreted_string_literal) @s",
        }

    # ---------- 工具 ----------
    def _func_name(self, node: Node, source: bytes) -> str:
        n = node.child_by_field_name("name")
        return self.text(n, source) if n else ""

    def _receiver_type(self, node: Node, source: bytes) -> str:
        """取方法的接收者类型：Go 把它放在 receiver 字段（parameter_list）。"""
        rcv = node.child_by_field_name("receiver")
        if rcv is None:
            return ""
        for p in rcv.children:
            if p.type != "parameter_declaration":
                continue
            t = p.child_by_field_name("type")
            if t is None:
                continue
            return self.text(t, source).lstrip("*").strip()
        return ""

    def _type_names(self, text: str) -> list[str]:
        skip = {"string", "int", "int64", "int32", "error", "bool", "byte", "float64", "context"}
        out = []
        import re
        for n in re.findall(r"\b([A-Z][A-Za-z0-9_]*)\b", text or ""):
            if n.lower() not in skip and n not in out:
                out.append(n)
        return out

    def _stdin_params(self, node: Node, source: bytes) -> tuple[list[str], str]:
        params: list[str] = []
        ret = ""
        plist = node.child_by_field_name("parameter_list")
        if plist:
            for p in plist.children:
                if p.type == "parameter_declaration":
                    t = p.child_by_field_name("type")
                    if t:
                        params.append(self.text(t, source))
        rt = node.child_by_field_name("result")
        if rt:
            ret = self.text(rt, source)
        elif node.child_by_field_name("type"):
            ret = self.text(node.child_by_field_name("type"), source)
        return params, ret

    def _entities(self, params: list[str], ret: str) -> list[EntityRef]:
        out: list[EntityRef] = []
        seen: set[tuple[str, str]] = set()
        for p in params:
            for n in self._type_names(p):
                if (n, "param") not in seen:
                    seen.add((n, "param"))
                    out.append(EntityRef(name=n, role="param"))
        for n in self._type_names(ret):
            if (n, "return") not in seen:
                seen.add((n, "return"))
                out.append(EntityRef(name=n, role="return"))
        return out

    # ---------- 接口发现 ----------
    def _doc_of(self, decl: Node, source: bytes) -> str:
        """取声明正上方紧邻的注释（Go 用 `//` 连续行或 `/* */`）。

        注释是声明的兄弟节点，方法遍历碰不到；必须逐行向上收集，且行号连续，
        否则会把上一个函数的历史注释挂到当前函数上。
        """
        node = decl.prev_named_sibling
        if node is None or node.type != "comment":
            return ""
        chunks: list[str] = []
        line = decl.start_point[0]
        while node is not None and node.type == "comment" and node.end_point[0] >= line - 1:
            chunks.append(self.text(node, source))
            line = node.start_point[0]
            node = node.prev_named_sibling
        chunks.reverse()
        # 紧邻注释与声明之间有空行时，循环一次都没进（Go 的 doc comment 不允许空行），
        # 此时应视为"没有注释"，而不是越界
        if not chunks:
            return ""
        if chunks[0].startswith("/*"):
            return clean_doc("\n".join(chunks))
        # 行注释逐行剥 `//`
        return "\n".join(ln.lstrip("/").strip() for ln in "\n".join(chunks).splitlines())

    def _semantics(self, name: str, doc: str) -> dict:
        """从注释提炼 title / description / tags / deprecated。

        两个来源，优先 swaggo 注解：
        1. `@Summary` / `@Description` / `@Tags` / `@Deprecated` 是**写给人看的
           对外契约**，直接照搬。实测 go-gin-example 的 15 个 handler 全都有
           `@Summary`，但普通注释里什么都没有——只读普通注释会让标题全空。
        2. 没有 swaggo 时退回 Go 的注释惯例：`// CreateUser 新建用户`，
           首词与函数名相同时剥掉（标题里留着函数名没人读得懂）。
        `Deprecated:` 是 Go 官方废弃标记约定，两种来源都认。
        """
        swag = swag_annotations(doc)
        low = (doc or "").lower()

        if swag.get("Summary"):
            title = swag["Summary"][0]
        else:
            body = doc_body(doc)
            title = body[0] if body else ""
            head = title.split(None, 1)
            if len(head) == 2 and head[0] == name:
                title = head[1].strip()
            # swaggo 的注解行不可能是标题，混进来只会让下游看到 "@Router /x [get]"
            if title.startswith("@"):
                title = ""

        if swag.get("Description"):
            # 多行 `@Description` 是同一段话的续行，按行拼回去
            desc = "\n".join(swag["Description"])
        else:
            body = doc_body(doc)
            # `Deprecated:` 是标记行，不是接口说明，不该混进 description；
            # swaggo 注解行同理
            rest = [
                ln for ln in body[1:]
                if not ln.lower().startswith("deprecated:") and not ln.startswith("@")
            ]
            desc = "\n".join(rest)

        tags: list[str] = []
        for raw in swag.get("Tags", []):
            tags.extend(t.strip() for t in raw.split(",") if t.strip())

        return {
            "title": title,
            "description": desc,
            "tags": tags,
            # `@Deprecated` 单独成行；swaggo 也接受 `@Deprecated true` 的写法
            "deprecated": (
                "Deprecated" in swag
                or any(v.lower() not in ("", "false") for v in swag.get("Deprecated", []))
                or "deprecated:" in low or "已废弃" in low
            ),
        }


    def _group_guards(self, root: Node, source: bytes) -> dict[str, list[tuple[int, str]]]:
        """变量名 → [(挂载行号, 中间件表达式)]。

        处理 `admin := r.Group("/admin", AuthMiddleware())` 与 `r.Use(JWTAuth())`
        两种写法。路径字面量不是中间件，天然被过滤掉（只收调用与标识符）。

        **行号必须留下**：gin 的 `Use` 只作用于之后注册的路由，
        `v1.Use(AuthMiddleware(true))` 写在文件中间时，前面的 `/users` 注册接口
        是裸的。只收名字不收行号，会把注册接口也标成"有鉴权"。
        """
        out: dict[str, list[tuple[int, str]]] = {}
        for node in self.walk(root):
            if node.type not in ("short_var_declaration", "var_spec"):
                continue
            left = node.child_by_field_name("left") or node.child_by_field_name("name")
            right = node.child_by_field_name("right") or node.child_by_field_name("value")
            if left is None or right is None:
                continue
            call = self.first_of_type(right, ("call_expression",))
            if call is None:
                continue
            fun = call.child_by_field_name("function")
            if fun is None or fun.type != "selector_expression":
                continue
            fnode = fun.child_by_field_name("field")
            if fnode is None or self.text(fnode, source).lower() not in ("group", "use"):
                continue
            args = call.child_by_field_name("arguments")
            names = [
                self.text(a, source)
                for a in (args.named_children if args is not None else [])
                if a.type in ("call_expression", "identifier")
            ]
            var_node = self.first_of_type(left, ("identifier",))
            if var_node is None or not names:
                continue
            at = call.start_point[0] + 1
            out.setdefault(self.text(var_node, source), []).extend(
                (at, n) for n in names
            )

        # `v1.Use(users.AuthMiddleware(false))` 是表达式语句，不是赋值，
        # 上面的分支收不到。真实项目普遍在拿到组之后单独挂中间件，
        # 漏掉这条会让整片接口的 auth 变成空数组。
        for node in self.walk(root):
            if node.type != "call_expression":
                continue
            fun = node.child_by_field_name("function")
            if fun is None or fun.type != "selector_expression":
                continue
            fnode = fun.child_by_field_name("field")
            if fnode is None or self.text(fnode, source).lower() != "use":
                continue
            obj = fun.child_by_field_name("operand")
            args = node.child_by_field_name("arguments")
            if obj is None or args is None:
                continue
            names = [
                self.text(a, source) for a in args.named_children
                if a.type in ("call_expression", "identifier")
            ]
            if names:
                at = node.start_point[0] + 1
                out.setdefault(self.text(obj, source), []).extend(
                    (at, n) for n in names
                )
        return out

    # ---------- 路由前缀（跨函数、跨文件） ----------
    def _group_chain(self, body: Node, source: bytes) -> dict[str, tuple[str, str]]:
        """函数体内 `v := r.Group("/api")` → {v: (r, "/api")}。

        gin 的路由前缀是一层层 `Group` 叠出来的，注册行只写相对路径。
        要把每层父表达式原样留下，留到收尾阶段再求值（父可能来自别的文件）。
        """
        chain: dict[str, tuple[str, str]] = {}
        for node in self.walk(body):
            if node.type not in ("short_var_declaration", "var_spec", "assignment_statement"):
                continue
            left = node.child_by_field_name("left") or node.child_by_field_name("name")
            right = node.child_by_field_name("right") or node.child_by_field_name("value")
            if left is None or right is None:
                continue
            call = self.first_of_type(right, ("call_expression",))
            if call is None:
                continue
            fun = call.child_by_field_name("function")
            if fun is None or fun.type != "selector_expression":
                continue
            fnode = fun.child_by_field_name("field")
            if fnode is None or self.text(fnode, source).lower() != "group":
                continue
            parent = fun.child_by_field_name("operand")
            args = call.child_by_field_name("arguments")
            path = ""
            if args is not None:
                for a in args.named_children:
                    if a.type in ("interpreted_string_literal", "raw_string_literal"):
                        path = self.unwrap_string(a, source)
                        break
            var_node = self.first_of_type(left, ("identifier",))
            if var_node is None or parent is None:
                continue
            chain[self.text(var_node, source)] = (self.text(parent, source), path)
        return chain

    def _router_param(self, decl: Node, source: bytes) -> str:
        """注册函数的入口参数名，如 `func ArticlesRegister(router *gin.RouterGroup)`。

        这个参数代表"调用方传进来的前缀"，本身不含任何路径信息。
        """
        params = decl.child_by_field_name("parameters")
        if params is None:
            return ""
        for p in params.named_children:
            if p.type != "parameter_declaration":
                continue
            typ = p.child_by_field_name("type")
            if typ is None:
                continue
            tname = self.text(typ, source)
            if "RouterGroup" in tname or "Engine" in tname or "Echo" in tname or "Group" in tname:
                n = p.child_by_field_name("name")
                if n is None:
                    n = next((c for c in p.named_children if c.type == "identifier"), None)
                if n is not None:
                    return self.text(n, source)
        return ""

    def _call_sites(self, body: Node, source: bytes) -> list[tuple[str, str, int]]:
        """函数体内的调用：(被调短名, 首个实参原文, 行号)。

        用于把「注册函数」与它的调用点接上：实参就是前缀表达式；
        行号用来判断该调用点之前挂了哪些中间件。
        """
        out: list[tuple[str, str]] = []
        for node in self.walk(body):
            if node.type != "call_expression":
                continue
            fun = node.child_by_field_name("function")
            args = node.child_by_field_name("arguments")
            if fun is None or args is None:
                continue
            name_node = fun.child_by_field_name("field") or fun
            first = next((a for a in args.named_children), None)
            if first is None:
                continue
            out.append((self.text(name_node, source), self.text(first, source),
                        node.start_point[0] + 1))
        return out

    def _imports(self, root: Node, source: bytes) -> dict[str, str]:
        """import 别名 → 包路径末段（`v1` → `v1`）。

        gin 的注册函数常与处理器分处两个包（`routers/router.go` 里注册
        `v1.GetTags`）。处理器名必须按**它所在包**记，否则链路入口会落到
        注册文件旁边同名的别的函数上。
        """
        out: dict[str, str] = {}
        for node in self.walk(root):
            if node.type != "import_spec":
                continue
            path = node.child_by_field_name("path")
            if path is None:
                continue
            pkg = self.unwrap_string(path, source).rstrip("/").split("/")[-1]
            name = next((c for c in node.named_children if c.type == "package_identifier"), None)
            alias = self.text(name, source) if name is not None else pkg
            if alias not in ("_", "."):
                out[alias] = pkg
        return out

    def extract_endpoints(self, root, source, rel_path, package="") -> list[Endpoint]:
        endpoints: list[Endpoint] = []
        imports = self._imports(root, source)
        decls: list[tuple[str, Node]] = []
        for key, cap in (("func", "f"), ("method", "m")):
            for f in self.captures(root, key).get(cap, []):
                hname = self._func_name(f, source)
                if hname:
                    # 语义按"所在包 + 函数名"登记。gin 项目里注册处（routers/router.go）
                    # 与处理器（routers/api/*.go）分属两个文件、两个包，只在本文件里
                    # 找 handler 的注释，swaggo 的 `@Summary` 一条都读不到。
                    self._func_sem[(_pkg_tail(package or rel_path), hname)] = self._semantics(
                        hname, self._doc_of(f, source)
                    )
                    decls.append((hname, f))
        guards = self._group_guards(root, source)
        self._guards_by_file[rel_path] = guards

        # 本文件的路由现场：路径只是相对值，前缀要等收尾阶段跨文件求值
        for hname, f in decls:
            body = f.child_by_field_name("body")
            if body is None:
                continue
            fkey = (rel_path, hname)
            self._group_chains[fkey] = self._group_chain(body, source)
            rparam = self._router_param(f, source)
            if rparam:
                self._router_params[fkey] = rparam
            for callee, arg, at in self._call_sites(body, source):
                self._call_graph.append((fkey, callee, arg, at))

            for c in self.walk(body):
                if c.type != "call_expression":
                    continue
                fun = c.child_by_field_name("function")
                if fun is None or fun.type != "selector_expression":
                    continue
                name_node = fun.child_by_field_name("field")
                if name_node is None:
                    continue
                fname = self.text(name_node, source)
                if fname.lower() not in ROUTE_METHODS:
                    continue
                operand = fun.child_by_field_name("operand")
                recv = self.text(operand, source) if operand is not None else ""
                args = c.child_by_field_name("arguments")
                path = ""
                found = False
                if args is not None:
                    for a in args.named_children:
                        if a.type in ("interpreted_string_literal", "raw_string_literal"):
                            path, found = self.unwrap_string(a, source), True
                            break
                # 首个实参必须是字符串字面量（允许空串表示"组根"）。
                # 没有这条，`db.Where(...).Delete(&m)` 会被当成 DELETE 路由，
                # 因为 `Delete` 同时是 gin 的路由方法和 gorm 的删除方法。
                if not found:
                    continue
                if path and not path.startswith("/"):
                    continue
                method = "GET" if fname.lower() in ("handlefunc", "handle") else fname.upper()
                handler, hnode = "", None
                howner = package or rel_path
                if args is not None:
                    for a in args.named_children:
                        if a.type == "identifier":
                            handler, hnode = self.text(a, source), a
                            break
                        if a.type == "selector_expression":
                            # `r.POST("/auth", api.GetAuth)` 跨包注册是 gin 的主流写法。
                            # 只认裸标识符会把它们全记成 anonymous，处理器名全丢。
                            fld = a.child_by_field_name("field")
                            obj = a.child_by_field_name("operand")
                            if fld is not None:
                                handler, hnode = self.text(fld, source), a
                                # 处理器在别的包：handler_class 跟着处理器走，
                                # 否则链路入口会按注册文件的包去找同名函数
                                if obj is not None:
                                    alias = self.text(obj, source)
                                    howner = imports.get(alias, alias)
                                break
                        if a.type == "func_literal":
                            hnode = a
                            break
                if not handler:
                    # 匿名 handler（`func(c *gin.Context){...}`）没有名字，
                    # 取整段源码当名字会让下游看到一行代码，这里只标位置。
                    handler = f"anonymous:{c.start_point[0] + 1}"

                sem = self._func_sem.get((howner, handler), {})
                auth = [
                    {"annotation": "middleware",
                     "expr": name[:-2] if name.endswith("()") else name}
                    for at, name in guards.get(recv, [])
                    # 只收挂载在本条路由之前（含同行）的中间件
                    if at <= c.start_point[0] + 1 and AUTH_MIDDLEWARE.search(name)
                ]
                ep = Endpoint(
                    id=make_endpoint_id(method, path or "/", f"{rel_path}:{handler}"),
                    http_method=method, path=path or "/",
                    handler_class=howner, handler_method=handler,
                    language=self.name, location=self.loc(c, rel_path),
                    annotations=[fname],
                    title=sem.get("title", ""),
                    description=sem.get("description", ""),
                    tags=list(sem.get("tags", [])),
                    deprecated=sem.get("deprecated", False),
                    auth=auth,
                    annotation_args={},
                )
                endpoints.append(ep)
                self._route_sites.append((fkey, recv, path, ep))
        return endpoints

    def finalize(self, endpoints: list[Endpoint]) -> list[Endpoint]:
        """把路由组前缀补进路径，并重算 id。

        典型结构（gin 官方 realworld 示例就是这种）：

            v1 := r.Group("/api")
            articles.ArticlesRegister(v1.Group("/articles"))

            func ArticlesRegister(router *gin.RouterGroup) {
                router.GET("/:slug", ArticleRetrieve)   // 相对路径
            }

        `/:slug` 单看是错路径，真实路由是 `/api/articles/:slug`。前缀写在**调用方**，
        所以要等所有文件解析完，再按"注册函数 ← 调用点实参"反向填回来。
        同一注册函数被多个前缀调用时，每个前缀各产出一条接口——这是真实存在的情况
        （同一套 handler 挂在不同前缀下），合并会丢接口。
        """
        if not self._route_sites:
            return endpoints

        # 被调用名 → 注册函数 key（同名函数按"有 RouterGroup 参数"过滤，避免误连）
        registrars: dict[str, list[tuple[str, str]]] = {}
        for fkey, rparam in self._router_params.items():
            registrars.setdefault(fkey[1], []).append(fkey)

        # 调用点：callee → [(调用方 key, 实参表达式)]
        callers: dict[str, list[tuple[tuple[str, str], str, int]]] = {}
        for fkey, callee, arg, at in self._call_graph:
            callers.setdefault(callee, []).append((fkey, arg, at))

        def prefixes(fkey: tuple[str, str], expr: str, seen: frozenset) -> list[str]:
            """求一个"路由组表达式"的绝对前缀集合。"""
            # 防环用 (函数, 表达式) 而不是函数：同一个函数里 `v1 → r` 是正常的
            # 多级父链，按函数去重会让第二级就断掉，只剩最后一段前缀。
            token = (fkey, expr)
            if token in seen:
                return [""]
            seen = seen | {token}
            expr = expr.strip()
            # `x.Group("/p")`：父表达式前缀 + "/p"
            m = re.match(r"^(.*)\.Group\((.*)\)$", expr, re.S)
            if m:
                parent, arg = m.group(1).strip(), m.group(2).strip()
                lit = re.match(r'^["`]([^"`]*)["`]', arg)
                sub = lit.group(1) if lit else ""
                return [self.join_path(p, sub) for p in prefixes(fkey, parent, seen)]
            chain = self._group_chains.get(fkey, {})
            if expr in chain:
                parent, sub = chain[expr]
                return [self.join_path(p, sub) for p in prefixes(fkey, parent, seen)]
            rparam = self._router_params.get(fkey, "")
            if expr == rparam:
                # 这一层的前缀由调用方决定，把所有调用点的前缀都收进来
                out: list[str] = []
                for caller_key, arg, _at in callers.get(fkey[1], []):
                    out.extend(prefixes(caller_key, arg, seen))
                return out or [""]
            # `gin.Default()` / `gin.New()` / echo 实例 / 外部变量：根，无前缀
            return [""]

        def middlewares(fkey: tuple[str, str], expr: str, seen: frozenset,
                        before: int) -> list[str]:
            """沿 Group 链收集中间件：`v1.Use(AuthMiddleware)` 覆盖 v1 下的全部路由。

            `before` 是"挂载必须早于这一行"的界限。gin 的 `Use` 只对之后注册的
            路由生效，忽略这一点会把注册接口（写在 `Use` 之前）也标成有鉴权。
            """
            token = (fkey, expr)
            if token in seen:
                return []
            seen = seen | {token}
            expr = expr.strip()
            m = re.match(r"^(.*)\.Group\((.*)\)$", expr, re.S)
            var = m.group(1).strip() if m else expr
            out = [
                name for at, name in self._guards_by_file.get(fkey[0], {}).get(var, [])
                if at <= before
            ]
            if m:
                out.extend(middlewares(fkey, var, seen, before))
            elif var == self._router_params.get(fkey, ""):
                for caller_key, arg, call_line in callers.get(fkey[1], []):
                    out.extend(middlewares(caller_key, arg, seen, call_line))
            return out

        rebuilt: dict[int, list[Endpoint]] = {}
        for fkey, recv, raw, ep in self._route_sites:
            bases = prefixes(fkey, recv, frozenset())
            mws = middlewares(fkey, recv, frozenset(), ep.location.line)
            merged: list[dict] = list(ep.auth)
            known = {a.get("expr") for a in merged}
            for name in dict.fromkeys(mws):
                if not AUTH_MIDDLEWARE.search(name):
                    continue
                expr = name[:-2] if name.endswith("()") else name
                if expr in known:
                    continue
                known.add(expr)
                merged.append({"annotation": "middleware", "expr": expr})
            made: list[Endpoint] = []
            for base in dict.fromkeys(bases):
                # gin 里组根的两种写法 `router.POST("")` 与 `router.POST("/")`
                # 映射到同一条路由，归一后再拼，否则会产出 `/api/users` 与
                # `/api/users/` 两条重复接口。
                path = self.join_path(base, raw.strip("/"))
                # 语义在收尾阶段才查：注册文件（routers/router.go）通常先于处理器
                # 文件（routers/api/*.go）被解析，那时 `_func_sem` 还是空的。
                sem = self._func_sem.get(
                    (_pkg_tail(ep.handler_class), ep.handler_method), {}
                )
                # 必须拷贝：同一注册处被多个前缀复用时，若原地改 path，
                # 后一条会覆盖前一条，最终只剩最后一个前缀的路径。
                made.append(replace(
                    ep, path=path, auth=merged,
                    title=sem.get("title") or ep.title,
                    description=sem.get("description") or ep.description,
                    tags=list(sem.get("tags") or ep.tags),
                    deprecated=sem.get("deprecated", ep.deprecated),
                    id=make_endpoint_id(
                        ep.http_method, path, f"{ep.location.file}:{ep.handler_method}"
                    ),
                ))
            rebuilt[id(ep)] = made

        # 只替换本语言的接口，其余语言原样透传并保持原有顺序
        out: list[Endpoint] = []
        seen_ids: set[str] = set()
        for ep in endpoints:
            for new_ep in rebuilt.get(id(ep), [ep]):
                if new_ep.id in seen_ids:
                    continue
                seen_ids.add(new_ep.id)
                out.append(new_ep)
        return out

    # ---------- 符号 ----------
    def extract_symbols(self, root, source, rel_path, package="") -> list[Symbol]:
        symbols: list[Symbol] = []
        pkg = package
        for t in self.captures(root, "typespec").get("t", []):
            name = self._func_name(t, source)
            if not name:
                continue
            typenode = t.child_by_field_name("type")
            kind = "interface" if typenode and typenode.type == "interface_type" else "class"
            qn = f"{pkg}.{name}" if pkg else name
            # 注意：接口的方法名不是"实现了谁"，Go 的实现关系靠方法集隐式匹配，
            # 由解析器按变量声明类型直接定位，不在这里伪造 implements。
            symbols.append(Symbol(
                kind=kind, name=name, qualified_name=qn, language=self.name,
                location=self.loc(t, rel_path),
            ))

        for key, kind in (("func", "function"), ("method", "method")):
            for f in self.captures(root, key).get("f" if key == "func" else "m", []):
                name = self._func_name(f, source)
                if not name:
                    continue
                recv = self._receiver_type(f, source) if kind == "method" else ""
                params, ret = self._stdin_params(f, source)
                owner = f"{pkg}.{recv}" if recv and pkg else recv
                qn = f"{owner}.{name}" if owner else (f"{pkg}.{name}" if pkg else name)
                symbols.append(Symbol(
                    kind=kind, name=name, qualified_name=qn, language=self.name,
                    location=self.loc(f, rel_path), declared_type=recv,
                    params=params, return_type=ret,
                    entities=self._entities(params, ret),
                    param_details=self._request_params(f, source, rel_path),
                    doc=self._doc_of(f, source),
                ))

        # 结构体字段：`type S struct { repo *UserRepo }` → 字段符号，
        # 否则 `s.repo.Select()` 这类调用无法推断接收者类型
        for node in self.walk(root):
            if node.type != "field_declaration":
                continue
            tnode = node.child_by_field_name("type")
            nnode = node.child_by_field_name("name")
            if tnode is None or nnode is None:
                continue
            symbols.append(Symbol(
                kind="field", name=self.text(nnode, source),
                qualified_name=self.text(nnode, source), language=self.name,
                location=self.loc(node, rel_path),
                declared_type=self.text(tnode, source).lstrip("*").strip(),
            ))
        return symbols

    # ---------- 请求输入面 ----------
    def _request_params(
        self, node: Node, source: bytes, rel_path: str = ""
    ) -> list[ParamInfo]:
        """从函数体反推这个 handler 从请求里读了哪些输入。

        Go 的签名里只有 `w http.ResponseWriter, r *http.Request` 这种框架对象，
        真正的外部输入是函数体里的 `c.Param("id")`、`c.Query("page")`、
        `c.ShouldBindJSON(&req)`。所以参数详情不从签名取，从读取动作取：
        `source` 是"这个值从哪来"，`type` 是能确定的类型（路径/查询串一律 string，
        body 取变量声明上的 struct 类型）。

        签名参数不产出条目：`r` 和 `c` 是框架句柄，不是输入面，
        混进去会让下游以为存在一个叫 `r` 的请求参数。
        """
        body = node.child_by_field_name("body")
        if body is None:
            return []
        # 变量 → 声明类型，供 `ShouldBindJSON(&req)` 回查 req 的 struct
        declared = {lv.name: lv.type_name for lv in self.extract_locals(body, source, rel_path)}
        out: list[ParamInfo] = []
        seen: set[str] = set()

        def add(name: str, ptype: str, kind: str, method: str) -> None:
            if not name or name in seen:
                return
            seen.add(name)
            out.append(ParamInfo(
                name=name, type=ptype, source=kind, annotations=[method],
            ))

        for n in self.walk(body):
            if n.type == "call_expression":
                fun = n.child_by_field_name("function")
                if fun is None:
                    continue
                operand_txt = ""
                if fun.type == "selector_expression":
                    fnode = fun.child_by_field_name("field")
                    method = self.text(fnode, source) if fnode else ""
                    obj = fun.child_by_field_name("operand")
                    operand_txt = self.text(obj, source).lower() if obj else ""
                else:
                    method = self.text(fun, source)
                kind = GO_INPUT_SOURCES.get(method.lower())
                if kind is None:
                    # `r.URL.Query().Get("x")`：Get 自身不带语义，看它的接收者
                    if method.lower() == "get" and "query()" in operand_txt:
                        kind = "query"
                    else:
                        continue
                args = n.child_by_field_name("arguments")
                first = next(iter(args.named_children), None) if args is not None else None
                if first is None:
                    continue
                if first.type in ("interpreted_string_literal", "raw_string_literal"):
                    add(self.unwrap_string(first, source), "string", kind, method)
                elif first.type == "unary_expression":
                    # `&req` —— 绑定目标，类型回查变量声明
                    ident = self.first_of_type(first, ("identifier",))
                    if ident is not None:
                        pname = self.text(ident, source)
                        add(pname, declared.get(pname, ""), kind, method)
                elif kind in GO_BINDING_KINDS and first.type == "identifier":
                    pname = self.text(first, source)
                    add(pname, declared.get(pname, ""), kind, method)
            elif n.type == "index_expression":
                # `mux.Vars(r)["id"]`：路径参数
                obj = n.child_by_field_name("operand")
                obj_txt = self.text(obj, source).lower() if obj is not None else ""
                if "vars(" not in obj_txt:
                    continue
                idx = n.child_by_field_name("index")
                if idx is not None and idx.type in ("interpreted_string_literal", "raw_string_literal"):
                    name = self.unwrap_string(idx, source)
                    add(name, "string", "path", "Vars")
        return self._apply_swag_params(out, self._doc_of(node, source))

    def _apply_swag_params(self, inferred: list[ParamInfo], doc: str) -> list[ParamInfo]:
        """用 `@Param` 声明覆盖/补充函数体推断出的参数。

        以声明为骨架：swaggo 列出的顺序就是文档里的顺序，`source`、`required`、
        说明、约束属性（`enums(A,B)`）都照搬；函数体推断出来但声明里没有的
        （`c.Query("page")` 没写进注释）追加在后面，不丢。

        冲突时以声明为准：`@Param username query string true` 与函数体里的
        `c.PostForm("username")` 不一致，说明代码和文档已经脱节——这时下游
        需要看到的是**契约**，实现细节留在推断里没有额外价值。
        """
        declared: list[tuple[str, str, str, bool, str, list[str]]] = []
        for raw in swag_annotations(doc).get("Param", []):
            parsed = parse_swag_param(raw)
            if parsed is not None:
                declared.append(parsed)
        if not declared:
            return inferred

        by_name = {p.name: p for p in inferred}
        out: list[ParamInfo] = []
        for name, loc, ptype, required, desc, attrs in declared:
            old = by_name.pop(name, None)
            anns = list(old.annotations) if old else []
            anns.extend(a for a in attrs if a not in anns)
            out.append(ParamInfo(
                name=name,
                type=ptype,
                source=SWAG_PARAM_SOURCE.get(loc.lower(), "unknown"),
                annotations=anns,
                description=desc,
                required=required,
            ))
        out.extend(by_name.values())
        return out


    # ---------- 实体定义 ----------
    def _struct_fields(self, node: Node, source: bytes) -> list[FieldInfo]:
        """提取 struct 字段：名字、类型、tag（tag 里带 json 名与校验规则）。"""
        out: list[FieldInfo] = []
        for lst in node.named_children:
            if lst.type != "field_declaration_list":
                continue
            for f in lst.named_children:
                if f.type != "field_declaration":
                    continue
                names: list[str] = []
                ftype = ""
                anns: list[str] = []
                for ch in f.named_children:
                    if ch.type == "field_identifier":
                        names.append(self.text(ch, source))
                    elif ch.type == "raw_string_literal":
                        # `json:"name,omitempty" binding:"required"` 拆成两条，
                        # 下游能直接读出对外字段名和校验规则
                        anns.extend(p for p in self.unwrap_string(ch, source).split() if p)
                    elif not ftype and ch.type not in ("comment",):
                        ftype = self.text(ch, source)
                # 内嵌字段（只有类型没有名字）是提升，字段归属不明确，不登记；
                # 未导出字段（小写开头）不参与 JSON 编解码，不是对外数据结构
                for name in names:
                    if not name[:1].isupper():
                        continue
                    out.append(FieldInfo(name=name, type=ftype, annotations=list(anns)))
        return out

    def extract_entities(
        self, root: Node, source: bytes, rel_path: str, package: str = ""
    ) -> list[EntityDef]:
        """导出 struct / interface 定义，顶层 entities[] 的数据源。

        只收 struct 与 interface：Go 的 `type UserID int64` 这类命名基础类型
        没有字段结构，放进 entities[] 只会让下游多一层无信息量的查找。
        """
        pkg = package
        out: list[EntityDef] = []
        for t in self.captures(root, "typespec").get("t", []):
            name = self._func_name(t, source)
            typenode = t.child_by_field_name("type")
            if not name or typenode is None:
                continue
            if typenode.type == "struct_type":
                kind, fields = "class", self._struct_fields(typenode, source)
            elif typenode.type == "interface_type":
                # 接口体里是方法签名，不是数据字段；方法已由 extract_symbols 收录
                kind, fields = "interface", []
            else:
                continue
            out.append(EntityDef(
                qualified_name=f"{pkg}.{name}" if pkg else name,
                name=name,
                package=pkg,
                kind=kind,
                language=self.name,
                fields=fields,
                location=self.loc(t, rel_path),
            ))
        return out

    # ---------- 调用 ----------
    def extract_calls(self, root, source, rel_path, package="") -> list[CallSite]:
        calls: list[CallSite] = []
        for c in self.captures(root, "call").get("c", []):
            fun = c.child_by_field_name("function")
            if fun is None:
                continue
            if fun.type == "selector_expression":
                obj = fun.child_by_field_name("operand")
                receiver = self.text(obj, source) if obj else ""
                name_node = fun.child_by_field_name("field")
                method = self.text(name_node, source) if name_node else ""
            else:
                receiver, method = "", self.text(fun, source)
            if method:
                calls.append(CallSite(
                    receiver=receiver, method=method, location=self.loc(c, rel_path)
                ))
        return calls

    # ---------- 局部变量 ----------
    def extract_locals(self, root, source, rel_path, package="") -> list[LocalVar]:
        """Go 的局部变量类型来自 `var x T` 或 `x := &T{}` 的复合字面量。"""
        out: list[LocalVar] = []
        for node in self.walk(root):
            if node.type == "short_var_declaration":
                names = self._left_names(node, source)
                right = node.child_by_field_name("right")
                type_name = ""
                if right is not None:
                    lit = self.first_of_type(right, ("composite_literal",))
                    if lit is not None:
                        tnode = lit.child_by_field_name("type") or self.first_of_type(
                            lit, ("type_identifier", "qualified_type")
                        )
                        type_name = self.text(tnode, source).lstrip("*").strip() if tnode else ""
                if names and type_name:
                    for n in names:
                        out.append(LocalVar(n, type_name, self.loc(node, rel_path)))
            elif node.type == "var_spec":
                tnode = node.child_by_field_name("type")
                nnode = node.child_by_field_name("name")
                if tnode is not None and nnode is not None:
                    out.append(LocalVar(
                        self.text(nnode, source),
                        self.text(tnode, source).lstrip("*").strip(),
                        self.loc(node, rel_path),
                    ))
        return out

    def _left_names(self, node: Node, source: bytes) -> list[str]:
        left = node.child_by_field_name("left")
        if left is None:
            return []
        return [
            self.text(n, source) for n in self.walk(left)
            if n.type == "identifier"
        ]

    def layer_hint(self, name, annotations, symbols_by_name):
        low = name.lower()
        if "handler" in low or "controller" in low:
            return "controller"
        if "repo" in low or "dao" in low or "store" in low:
            return "mapper"
        if "service" in low:
            return "service_impl" if "impl" in low else "service"
        return "unknown"
