"""Java / Spring Boot 适配器。

接口发现：@RestController + @RequestMapping / @GetMapping 等
链路解析：Controller 字段注入 → Service 接口 → Impl → Mapper
实体提取：方法参数 / 返回值 / 局部变量中的 DTO / VO / Entity
"""
from __future__ import annotations

import re

from tree_sitter import Language, Node

import tree_sitter_java as tsj

from ..core.adapter import LanguageAdapter
from ..models import (
    CallSite, Endpoint, EntityDef, EntityRef, FieldInfo, LocalVar, Location,
    ParamInfo, Symbol, make_endpoint_id,
)

HTTP_ANNOTATIONS = {
    "requestmapping", "getmapping", "postmapping", "putmapping",
    "deletemapping", "patchmapping",
}
HTTP_METHOD_BY_ANN = {
    "getmapping": "GET", "postmapping": "POST", "putmapping": "PUT",
    "deletemapping": "DELETE", "patchmapping": "PATCH", "requestmapping": "ANY",
}
ROUTE_ANNS = {"controller", "restcontroller", "requestmapping"}
# 声明接口权限要求的注解（小写）。表达式原文进 endpoint.auth，供审计判断有无防护
AUTH_ANNOTATIONS = {
    "preauthorize", "postauthorize", "secured", "rolesallowed",
    "requirespermissions", "requiresroles", "permissioncheck",
}
# 参数来源注解（小写）→ source 取值。这张表就是"参数从哪来"的唯一判定依据
PARAM_SOURCE_BY_ANN = {
    "requestbody": "body",
    "requestpart": "body",
    "requestparam": "query",
    "modelattribute": "form",
    "pathvariable": "path",
    "requestheader": "header",
    "cookievalue": "cookie",
}
# 无注解时 Spring 把"简单类型"当 @RequestParam 处理；复杂类型绑定方式取决于
# Content-Type，静态扫描无法确定，一律 unknown（不猜）
SIMPLE_PARAM_TYPES = {
    "String", "CharSequence", "int", "Integer", "long", "Long", "short", "Short",
    "byte", "Byte", "char", "Character", "boolean", "Boolean", "float", "Float",
    "double", "Double", "BigDecimal", "BigInteger", "Date", "LocalDate",
    "LocalDateTime", "LocalTime", "Instant", "Timestamp", "UUID",
}
TYPE_NODE_TYPES = (
    "type_identifier", "generic_type", "array_type", "integral_type",
    "floating_point_type", "boolean_type", "void_type", "scoped_type_identifier",
    "type_list",
)


class JavaAdapter(LanguageAdapter):
    name = "java"
    extensions = (".java",)
    route_annotations = tuple(sorted(HTTP_ANNOTATIONS | ROUTE_ANNS))

    def make_language(self) -> Language:
        return Language(tsj.language())

    def queries(self) -> dict[str, str]:
        return {
            "package": "(package_declaration) @p",
            "class": "(class_declaration) @c",
            "interface": "(interface_declaration) @i",
            "method": "(method_declaration) @m",
            "field": "(field_declaration) @f",
            "annotation": "(annotation) @a",
            "marker": "(marker_annotation) @a",
            "superclass": "(superclass) @s",
            "super_iface": "(super_interfaces) @si",
            "call": "(method_invocation) @c",
            "local": "(local_variable_declaration) @l",
        }

    # ---------- 辅助 ----------
    def _package(self, root: Node, source: bytes, fallback: str) -> str:
        caps = self.captures(root, "package")
        if "p" not in caps:
            return fallback.replace("/", ".")
        node = caps["p"][0]
        for ch in node.children:
            if ch.type in ("scoped_identifier", "identifier"):
                return self.text(ch, source)
        return fallback.replace("/", ".")

    def _arg_value(self, node: Node | None, source: bytes):
        """注解参数值归一：字面量去引号，数组展开为 list，其余保留源码原文。"""
        if node is None:
            return ""
        if node.type in ("string_literal", "text_block"):
            return self.unwrap_string(node, source)
        if node.type == "element_value_array_initializer":
            return [
                self._arg_value(c, source)
                for c in node.children
                if c.type not in ("{", "}", ",")
            ]
        return self.text(node, source).strip()

    def _arg_kv(self, arg_list: Node, source: bytes) -> dict:
        """把 annotation_argument_list 解析成 {参数名小写: 值}。

        `@GetMapping("/x")` 这种单值写法归一到 `value` 键；
        `@Tag(name = "order")` 按参数名取键。非字面量（如 `RequestMethod.POST`、
        `Constants.PREFIX`）保留源码原文——静态扫描无法求值，交使用方判断。
        """
        kv: dict = {}
        for ch in arg_list.children:
            if ch.type == "element_value_pair":
                parts = [c for c in ch.children if c.type not in ("=", ",")]
                if len(parts) >= 2:
                    key = self.text(parts[0], source).strip().lower()
                    kv[key] = self._arg_value(parts[1], source)
            elif ch.type in ("{", "}", "(", ")", ",", "@"):
                continue
            else:
                kv.setdefault("value", self._arg_value(ch, source))
        return kv

    def _bare_type(self, node: Node, source: bytes) -> list[str]:
        """取一个类型节点的名字，剥掉泛型实参。

        `implements AuthService<HttpServletRequest>` 在语法树里是 `generic_type`，
        只认 `type_identifier` 会让整条 implements 丢失——接口因此绑不到实现类，
        链路在"调接口方法"这一跳断掉（实测 某开源后台项目的 `/auth/check`，
        `authService.getAuthUser(...)` 解析为空）。泛型实参对"找到实现类"这件事
        没有意义，剥掉即可，不猜具体类型。
        """
        if node.type in ("type_identifier", "scoped_type_identifier"):
            return [self.text(node, source)]
        if node.type == "generic_type":
            for ch in node.children:
                if ch.type in ("type_identifier", "scoped_type_identifier"):
                    return [self.text(ch, source)]
        return []

    def _annotations_of(self, decl: Node, source: bytes) -> tuple[list[str], dict[str, dict]]:
        """返回 decl 的 modifiers 上的注解名列表与全量参数键值。

        返回的 dict 以注解名小写为键，值为该注解的参数字典。原先只取"第一个
        字符串参数"的做法会把 @Operation(summary/description)、@Tag(name)、
        @PreAuthorize 的权限表达式统统丢掉，这里改为全量保留。
        """
        names: list[str] = []
        detail: dict[str, dict] = {}
        for ch in decl.children:
            if ch.type != "modifiers":
                continue
            for ann in ch.children:
                if ann.type not in ("annotation", "marker_annotation"):
                    continue
                nm = ""
                for sub in ann.children:
                    if sub.type in ("identifier", "scoped_identifier"):
                        nm = self.text(sub, source).split(".")[-1]
                        break
                if not nm:
                    continue
                names.append(nm)
                kv: dict = {}
                for sub in ann.children:
                    if sub.type == "annotation_argument_list":
                        kv = self._arg_kv(sub, source)
                        break
                detail[nm.lower()] = kv
        return names, detail

    def _join_path(self, base: str, sub: str) -> str:
        """拼类级与方法级路由，产出一条规范化后的 Spring 路径。

        三种真实写法需要区别对待：
        - 方法注解无参（`@PostMapping`）：直接拼接会得到 `/api/users/`，
          而 Spring 的实际路由是 `/api/users`，尾斜杠会污染下游的路径匹配；
        - 类级路径缺前导斜杠（`@RequestMapping("admin/count")`）：Spring 内部
          会规范成 `/admin/count/...`，这里补上，保证所有 path 以 `/` 开头；
        - 以 `${...}` 占位符开头的路径（`${oss.http.prefix:}/oss/bucket`）：
          前缀由配置中心决定，可能自带 `http://host:port`，补前导斜杠会把
          它变成 `/http://...` 这种错误路径，因此原样保留。
        """
        base = base.strip()
        sub = sub.strip()
        return self.join_path(base, sub)

    def _path_of(self, kv: dict) -> str:
        """从路由注解参数里取路径：value 优先，其次 path；数组取第一个。"""
        for key in ("value", "path"):
            v = kv.get(key)
            if isinstance(v, list):
                v = v[0] if v else ""
            if isinstance(v, str) and v:
                return v
        return ""

    def _doc_of(self, decl: Node, source: bytes) -> str:
        """取声明上方紧邻的文档注释原文，剥离 `/** */` 与行首星号。

        注释在 AST 里是声明的**兄弟节点**而非子节点，方法遍历碰不到它；
        因此只能用 prev_named_sibling 取。中间隔了空行时，只有 `/**` 开头的
        Javadoc 且空行里没有任何代码/标点才继续认领——业务代码里 Javadoc 与
        注解之间空一行很常见，不能一律当成"历史注释"丢弃。
        """
        prev = decl.prev_named_sibling
        if prev is None or prev.type not in ("block_comment", "line_comment"):
            return ""
        if decl.start_point[0] - prev.end_point[0] > 1:
            raw_comment = self.text(prev, source).lstrip()
            between = source[prev.end_byte : decl.start_byte].decode(
                "utf-8", errors="replace"
            )
            if not raw_comment.startswith("/**") or between.strip():
                return ""
        raw = self.text(prev, source).strip()
        if raw.startswith("/**"):
            raw = raw[3:]
        elif raw.startswith("/*"):
            raw = raw[2:]
        elif raw.startswith("//"):
            raw = raw[2:]
        if raw.endswith("*/"):
            raw = raw[:-2]
        lines: list[str] = []
        for ln in raw.splitlines():
            ln = ln.strip()
            if ln.startswith("*"):
                ln = ln[1:].strip()
            lines.append(ln)
        while lines and not lines[0]:
            lines.pop(0)
        while lines and not lines[-1]:
            lines.pop()
        return "\n".join(lines)

    @staticmethod
    def _as_str(value) -> str:
        """注解参数可能是 list（数组写法），统一成可读字符串。"""
        if isinstance(value, list):
            return ", ".join(str(x) for x in value)
        return str(value or "")

    def _semantics(self, anns: list[str], detail: dict[str, dict], doc: str) -> dict:
        """提炼接口语义字段，返回 title/description/tags/deprecated/hidden/auth。

        取值优先级（契约，勿随意调整，否则跨项目结果不可比）：
          title       = @Operation.summary > @ApiOperation.value > 文档注释首个正文行
          description = @Operation.description > @ApiOperation.notes > 文档注释其余正文行
        文档注释中的 `@param`/`@return` 等标签行不进入 description，完整原文在
        symbol.doc 里。
        """
        op = detail.get("operation", {})
        api = detail.get("apioperation", {})

        body: list[str] = []
        for ln in (doc or "").splitlines():
            if ln.startswith("@"):
                continue
            if ln.strip():
                body.append(ln.strip())

        title = self._as_str(op.get("summary")) or self._as_str(api.get("value"))
        desc = self._as_str(op.get("description")) or self._as_str(api.get("notes"))
        if not title and body:
            title = body[0]
            body = body[1:]
        if not desc and body:
            desc = "\n".join(body)

        tags: list[str] = []
        for key in ("tag", "api"):
            kv = detail.get(key)
            if not kv:
                continue
            for field in ("name", "tags", "value"):
                v = kv.get(field)
                items = v if isinstance(v, list) else ([v] if isinstance(v, str) and v else [])
                for it in items:
                    if isinstance(it, str) and it and it not in tags:
                        tags.append(it)

        lows = {a.lower() for a in anns}
        deprecated = "deprecated" in lows or self._as_str(op.get("deprecated")).lower() == "true"
        hidden = (
            "apiignore" in lows
            or "hidden" in lows
            or self._as_str(op.get("hidden")).lower() == "true"
        )

        auth: list[dict[str, str]] = []
        for nm in anns:
            low = nm.lower()
            if low not in AUTH_ANNOTATIONS:
                continue
            kv = detail.get(low, {})
            auth.append({"annotation": nm, "expr": self._as_str(kv.get("value", ""))})

        return {
            "title": title,
            "description": desc,
            "tags": tags,
            "deprecated": deprecated,
            "hidden": hidden,
            "auth": auth,
        }

    def _method_sig_parts(self, node: Node, source: bytes) -> tuple[str, list[str], str]:
        """从 method_declaration 提取 (name, params_types, return_type)。"""
        name = ""
        params: list[str] = []
        ret = ""
        for ch in node.children:
            t = ch.type
            if t == "identifier" and not name:
                name = self.text(ch, source)
            elif t == "formal_parameters":
                for p in ch.children:
                    if p.type != "formal_parameter":
                        continue
                    for pc in p.children:
                        if pc.type in TYPE_NODE_TYPES:
                            params.append(self.text(pc, source))
                            break
            elif t in TYPE_NODE_TYPES:
                ret = self.text(ch, source)
        return name, params, ret

    def _params_of(self, node: Node, source: bytes) -> list[ParamInfo]:
        """解析方法的形参列表：名字、类型、来源注解、校验注解、参数级说明。

        参数在 AST 里是 `formal_parameter`：[modifiers(注解), type, identifier]。
        注解挂在 `modifiers` 子节点上，所以能直接复用 `_annotations_of()`。

        `source` 只按注解表和"简单类型"规则推导，两者都不命中时填 `unknown`：
        复杂类型无注解时 Spring 的绑定方式取决于 Content-Type，静态扫描看不出来，
        猜错会让下游把 query 参数当 body 分析。
        """
        out: list[ParamInfo] = []
        for ch in node.children:
            if ch.type != "formal_parameters":
                continue
            for p in ch.children:
                if p.type != "formal_parameter":
                    continue
                anns, detail = self._annotations_of(p, source)
                ptype, pname = "", ""
                for sub in p.children:
                    if sub.type in TYPE_NODE_TYPES and not ptype:
                        ptype = self.text(sub, source)
                    elif sub.type == "identifier":
                        pname = self.text(sub, source)
                if not pname:
                    continue

                kind = "unknown"
                for a in anns:
                    hit = PARAM_SOURCE_BY_ANN.get(a.lower())
                    if hit:
                        kind = hit
                        break
                if kind == "unknown":
                    base = ptype.split("<")[0].strip().split(".")[-1]
                    if base in SIMPLE_PARAM_TYPES:
                        kind = "query"
                    elif base.endswith("MultipartFile"):
                        kind = "body"

                desc = ""
                for key in ("parameter", "apiparam"):
                    kv = detail.get(key) or {}
                    val = kv.get("description") or kv.get("value") or ""
                    if isinstance(val, str) and val:
                        desc = val
                        break

                # 显式 required=false 或有默认值，才认定为非必填
                required = True
                for kv in detail.values():
                    if str(kv.get("required", "")).strip().lower() == "false":
                        required = False
                    if str(kv.get("defaultvalue", "")).strip():
                        required = False

                out.append(ParamInfo(
                    name=pname, type=ptype, source=kind, annotations=anns,
                    description=desc, required=required,
                ))
        return out

    def _fields_of(self, decl: Node, source: bytes) -> list[FieldInfo]:
        """提取类体内声明的字段（不展开父类字段，父类用 extends 指路）。

        `private String a, b;` 一条声明含多个变量，要逐个产出。
        """
        out: list[FieldInfo] = []
        for ch in decl.children:
            if ch.type not in ("class_body", "interface_body"):
                continue
            for f in ch.children:
                if f.type != "field_declaration":
                    continue
                # static 字段不是实体数据结构（serialVersionUID、常量表），跳过
                is_static = False
                for sub in f.children:
                    if sub.type == "modifiers" and re.search(r"\bstatic\b", self.text(sub, source)):
                        is_static = True
                        break
                if is_static:
                    continue
                anns, _ = self._annotations_of(f, source)
                ftype = ""
                names: list[str] = []
                for sub in f.children:
                    if sub.type in TYPE_NODE_TYPES and not ftype:
                        ftype = self.text(sub, source)
                    elif sub.type == "variable_declarator":
                        for vc in sub.children:
                            if vc.type == "identifier":
                                names.append(self.text(vc, source))
                                break
                for n in names:
                    out.append(FieldInfo(name=n, type=ftype, annotations=list(anns)))
        return out

    def extract_entities(
        self, root: Node, source: bytes, rel_path: str, package: str = ""
    ) -> list[EntityDef]:
        """导出全项目的实体定义（类/接口/枚举），顶层 entities[] 的数据源。

        与 `extract_symbols` 的区别：Symbol 描述"符号"，会被复制到每个链路节点里，
        不能带字段（体积会爆）；EntityDef 全项目只出现一次，专门承载字段结构。
        """
        pkg = self._package(root, source, package)
        out: list[EntityDef] = []
        for cap_key, cap_name, kind in (
            ("class", "c", "class"), ("interface", "i", "interface")
        ):
            for decl in self.captures(root, cap_key).get(cap_name, []):
                name = ""
                for ch in decl.children:
                    if ch.type == "identifier":
                        name = self.text(ch, source)
                        break
                if not name:
                    continue
                ext: list[str] = []
                impl: list[str] = []
                for sub in decl.children:
                    if sub.type == "superclass":
                        for n in sub.children:
                            ext.extend(self._bare_type(n, source))
                    elif sub.type == "super_interfaces":
                        for n in sub.children:
                            if n.type == "type_list":
                                for t in n.children:
                                    impl.extend(
                                        x.split(".")[-1] for x in self._bare_type(t, source)
                                    )
                out.append(EntityDef(
                    qualified_name=f"{pkg}.{name}" if pkg else name,
                    name=name,
                    package=pkg,
                    kind=kind,
                    language=self.name,
                    extends=ext,
                    implements=impl,
                    fields=self._fields_of(decl, source),
                    location=self.loc(decl, rel_path),
                ))
        return out

    def _type_names(self, type_text: str) -> list[str]:
        """从 List<UserVO> / Map<String,UserVO> 中提取实体名。"""
        skip = {
            "string", "integer", "long", "int", "boolean", "void", "double", "float",
            "bigdecimal", "object", "list", "map", "set", "page", "ipage", "responseentity",
            "result", "r", "optional", "collection", "arraylist", "hashmap", "byte", "short",
            "datetime", "localdate", "localdatetime", "date", "multipartfile", "httpServletRequest",
        }
        names = re.findall(r"\b([A-Z][A-Za-z0-9_]*)\b", type_text or "")
        return [n for n in names if n.lower() not in skip]

    def _entities_from_method(self, node: Node, source: bytes) -> list[EntityRef]:
        _, params, ret = self._method_sig_parts(node, source)
        out: list[EntityRef] = []
        seen: set[tuple[str, str]] = set()
        for p in params:
            for n in self._type_names(p):
                key = (n, "param")
                if key not in seen:
                    seen.add(key)
                    out.append(EntityRef(name=n, role="param"))
        for n in self._type_names(ret):
            key = (n, "return")
            if key not in seen:
                seen.add(key)
                out.append(EntityRef(name=n, role="return"))
        return out

    # ---------- 接口发现 ----------
    def extract_endpoints(
        self, root: Node, source: bytes, rel_path: str, package: str = ""
    ) -> list[Endpoint]:
        pkg = self._package(root, source, package)
        endpoints: list[Endpoint] = []
        class_caps = self.captures(root, "class").get("c", [])
        for cls in class_caps:
            cls_name = ""
            for ch in cls.children:
                if ch.type == "identifier":
                    cls_name = self.text(ch, source)
                    break
            cls_anns, cls_detail = self._annotations_of(cls, source)
            if not any(a.lower() in ROUTE_ANNS for a in cls_anns):
                continue
            base_path = self._path_of(cls_detail.get("requestmapping", {}))
            # 类级分组（@Tag/@Api）向所有方法继承，方法级再各自追加
            cls_sem = self._semantics(cls_anns, cls_detail, self._doc_of(cls, source))
            body = None
            for ch in cls.children:
                if ch.type == "class_body":
                    body = ch
                    break
            if body is None:
                continue
            for method in [c for c in body.children if c.type == "method_declaration"]:
                anns, detail = self._annotations_of(method, source)
                hit = [a for a in anns if a.lower() in HTTP_ANNOTATIONS]
                if not hit:
                    continue
                ann_name = hit[0].lower()
                sub_path = self._path_of(detail.get(ann_name, {}))
                full_path = self._join_path(base_path, sub_path)
                mname, _, _ = self._method_sig_parts(method, source)
                qname = f"{pkg}.{cls_name}.{mname}" if pkg else f"{cls_name}.{mname}"
                http_method = HTTP_METHOD_BY_ANN.get(ann_name, "ANY")
                eid = make_endpoint_id(http_method, full_path, qname)
                sem = self._semantics(anns, detail, self._doc_of(method, source))
                if not sem["tags"]:
                    sem["tags"] = list(cls_sem["tags"])
                endpoints.append(
                    Endpoint(
                        id=eid,
                        http_method=http_method,
                        path=full_path,
                        handler_class=f"{pkg}.{cls_name}" if pkg else cls_name,
                        handler_method=mname,
                        language=self.name,
                        location=self.loc(method, rel_path),
                        annotations=anns,
                        class_annotations=cls_anns,
                        class_annotation_args=cls_detail if self.emit_annotation_args else {},
                        entities=self._entities_from_method(method, source),
                        title=sem["title"],
                        description=sem["description"],
                        tags=sem["tags"],
                        deprecated=sem["deprecated"],
                        hidden=sem["hidden"],
                        auth=sem["auth"],
                        annotation_args=detail if self.emit_annotation_args else {},
                    )
                )
        return endpoints

    # ---------- 符号索引 ----------
    def extract_symbols(
        self, root: Node, source: bytes, rel_path: str, package: str = ""
    ) -> list[Symbol]:
        pkg = self._package(root, source, package)
        symbols: list[Symbol] = []

        for cap_key, cap_name, kind in (
            ("class", "c", "class"), ("interface", "i", "interface")
        ):
            for decl in self.captures(root, cap_key).get(cap_name, []):
                name = ""
                for ch in decl.children:
                    if ch.type == "identifier":
                        name = self.text(ch, source)
                        break
                if not name:
                    continue
                anns, _ = self._annotations_of(decl, source)
                impl: list[str] = []
                ext: list[str] = []
                for sub in decl.children:
                    if sub.type == "superclass":
                        for n in sub.children:
                            ext.extend(self._bare_type(n, source))
                    elif sub.type == "super_interfaces":
                        for n in sub.children:
                            if n.type == "type_list":
                                for t in n.children:
                                    impl.extend(
                                        x.split(".")[-1] for x in self._bare_type(t, source)
                                    )
                qn = f"{pkg}.{name}" if pkg else name
                symbols.append(Symbol(
                    kind=kind, name=name, qualified_name=qn, language=self.name,
                    location=self.loc(decl, rel_path), annotations=anns,
                    implements=impl, extends=ext,
                    doc=self._doc_of(decl, source),
                ))
                # 类内方法
                for ch in decl.children:
                    if ch.type not in ("class_body", "interface_body"):
                        continue
                    for m in [c for c in ch.children if c.type == "method_declaration"]:
                        mn, params, ret = self._method_sig_parts(m, source)
                        if not mn:
                            continue
                        mans, _ = self._annotations_of(m, source)
                        symbols.append(Symbol(
                            kind="method", name=mn, qualified_name=f"{qn}.{mn}",
                            language=self.name, location=self.loc(m, rel_path),
                            annotations=mans, params=params, return_type=ret,
                            param_details=self._params_of(m, source),
                            entities=self._entities_from_method(m, source),
                            doc=self._doc_of(m, source),
                        ))

        # 字段声明（用于变量 → 类型映射）
        for f in self.captures(root, "field").get("f", []):
            ftype, fname = "", ""
            for ch in f.children:
                if ch.type in ("type_identifier", "generic_type", "scoped_type_identifier"):
                    ftype = self.text(ch, source)
                elif ch.type == "variable_declarator":
                    for sub in ch.children:
                        if sub.type == "identifier":
                            fname = self.text(sub, source)
                            break
            if fname:
                symbols.append(Symbol(
                    kind="field", name=fname, qualified_name=fname,
                    language=self.name, location=self.loc(f, rel_path),
                    declared_type=ftype,
                ))
        return symbols

    # ---------- 局部变量 ----------
    def extract_locals(
        self, root: Node, source: bytes, rel_path: str, package: str = ""
    ) -> list[LocalVar]:
        """Java 局部变量：`UserService svc = new UserServiceImpl();`。

        用 query 而不是 `self.walk(root)`：walk 在 Python 层递归全部节点，
        8990 个文件上要访问 7400 万次节点；query 在 C 层匹配，同一个大项目
        从 31 秒降到 2 秒以内，结果集完全一致。
        """
        out: list[LocalVar] = []
        for node in self.captures(root, "local").get("l", []):
            tnode = node.child_by_field_name("type")
            if tnode is None:
                continue
            type_name = self.text(tnode, source).strip()
            for d in node.children:
                if d.type != "variable_declarator":
                    continue
                nnode = d.child_by_field_name("name")
                if nnode is None:
                    continue
                inferred = type_name
                value = d.child_by_field_name("value")
                if value is not None and value.type == "object_creation_expression":
                    ctor = value.child_by_field_name("type")
                    if ctor is not None:
                        inferred = self.text(ctor, source).strip()
                if inferred:
                    out.append(LocalVar(
                        self.text(nnode, source), inferred, self.loc(d, rel_path)
                    ))
        return out

    # ---------- 调用点 ----------
    def extract_calls(
        self, root: Node, source: bytes, rel_path: str, package: str = ""
    ) -> list[CallSite]:
        calls: list[CallSite] = []
        for c in self.captures(root, "call").get("c", []):
            recv_node = c.child_by_field_name("object")
            name_node = c.child_by_field_name("name")
            receiver = self.text(recv_node, source) if recv_node else ""
            method = self.text(name_node, source) if name_node else ""
            # 去掉 this. 前缀
            if receiver.startswith("this."):
                receiver = receiver[5:]
            if method:
                calls.append(CallSite(
                    receiver=receiver, method=method, location=self.loc(c, rel_path)
                ))
        return calls

    def layer_hint(self, name, annotations, symbols_by_name):
        anns = {a.lower() for a in annotations}
        if anns & HTTP_ANNOTATIONS or anns & {"controller", "restcontroller"}:
            return "controller"
        low = name.lower()
        if "mapper" in low or "repository" in low or "dao" in low:
            return "mapper"
        if "impl" in low:
            return "service_impl"
        if "service" in low:
            return "service"
        return super().layer_hint(name, annotations, symbols_by_name)
