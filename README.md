# chainmap

[![CI](https://github.com/ALisCat/chainmap/actions/workflows/ci.yml/badge.svg)](https://github.com/ALisCat/chainmap/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![License](https://img.shields.io/badge/license-AGPL--3.0-blue)
![Languages](https://img.shields.io/badge/languages-Java%20%7C%20Go%20%7C%20Python%20%7C%20TypeScript-orange)

静态扫描项目源码，提取所有对外接口，并沿调用链向下追踪实现类与实体类型，输出一条完整的数据链路（止于 Mapper/Repository 方法签名，不解析 SQL 查询阶段）。

## 设计目标

- **一次扫描**：输入项目根目录，输出接口清单 + 每条接口的调用链 + 沿途实体
- **多语言**：Java / Go / Python / TypeScript，可插拔适配器
- **双形态**：核心库（`import chainmap`）+ 命令行工具（`chainmap scan`）
- **三种输出**：JSON（机器消费）、Markdown（阅读归档）、Mermaid（可视化）

## 技术选型

基于 tree-sitter 0.26（官方 Python binding）+ 各语言预编译 grammar wheel。选它的原因：

- 一套 C API + 一套 query 语法覆盖多语言，新增语言只需实现适配器
- grammar wheel 自带编译产物，Windows 无需本地 C++ 工具链，可离线扫描
- 容错解析：源码有语法错误仍能提取大部分结构

链路深度按语言区分（tree-sitter 只给语法树，不给类型绑定，需靠适配器启发式）：

| 语言 | 接口发现 | 路由前缀 | 实现绑定 | 入参来源 / 实体字段 / 接口语义 | 深度 |
|---|---|---|---|---|---|
| Java | Spring MVC 注解 | 类级 `@RequestMapping` | implements + 命名约定 + @Qualifier | 注解 + 类字段 + Javadoc | 深 |
| Go | net/http / gin / echo 路由 | 调用方的 `Group` 链 | 方法集 + struct 方法匹配 | swaggo `@Param` + 函数体读取动作 + struct tag | 中 |
| Python | FastAPI / Flask 装饰器 | `APIRouter` + `include_router` + 常量 | 继承 + 类型注解 | 参数默认值 / `request.*` + 类属性 + docstring | 中 |
| TypeScript | NestJS 装饰器 / Express 路由 | `setGlobalPrefix` | implements + 构造函数注入 | 参数装饰器 + DTO 字段 + Swagger 装饰器 | 中 |

「路由前缀」这一列是 v3.4 补的：非 Java 语言的注册处只写相对路径，前缀在别处
（Go 在调用方、FastAPI 在 `include_router`、NestJS 在 `main.ts`）。工具会等所有文件
解析完再反向求值，因此 `router.GET("/:slug")` 能正确产出 `/api/articles/:slug`，
而不是一条对不上真实路由的 `/:slug`。

## 安装

```bash
pip install tree-sitter==0.26.0 \
  tree-sitter-java==0.23.5 \
  tree-sitter-go==0.25.0 \
  tree-sitter-python==0.25.0 \
  tree-sitter-typescript==0.23.2 \
  tree-sitter-javascript==0.25.0
pip install -e .
```

> 注：部分国内镜像源缺少这些包，如需从官方源安装加 `-i https://pypi.org/simple`。

## 用法

### CLI

```bash
chainmap scan /path/to/project \
  --languages java,go,python,typescript \
  --format json,markdown,mermaid \
  --output ./chainmap-out
```

常用参数：

| 参数 | 默认值 | 说明 |
|---|---|---|
| `--languages, -l` | 自动（全部已装 grammar） | 启用的语言，逗号分隔。不填时自动加载所有已安装适配器，缺失的 grammar 记入 `stats.unavailable_languages`；**显式指定时缺失会直接报错** |
| `--format, -f` | 全部 | 输出格式，逗号分隔 |
| `--output, -o` | `./chainmap-out` | 输出目录 |
| `--max-depth` | 12 | 最大递归深度 |
| `--exclude` | 空 | 额外忽略的目录名 |
| `--no-default-ignore` | 关 | 关闭默认忽略规则（不再跳过 `target`/`.git`、备份拷贝目录、前端静态资源、`*.min.js` 与测试文件） |
| `--include-tests` | 关 | 把测试代码也纳入扫描。默认跳过 `*_test.go` / `test_*.py` / `*.spec.ts` / `*Test.java` 等——测试里注册的路由不对外暴露，扫进来会让接口清单混入打不到的路径 |
| `--no-annotation-args` | 关 | 不输出注解原始键值（`annotation_args` 置空），减小 JSON 体积；语义字段不受影响 |
| `--no-entity-fields` | 关 | 不输出实体字段（`entities[].fields` 置空，条目与限定名保留），减小 JSON 体积 |
| `--no-index` | 关 | 不产出 `index.json`（接口摘要索引，约为主文件体积的 3%~6%） |
| `--split-by-endpoint` | 关 | 额外把每条链路拆成 `chains/<id>.json`，便于按接口单独读取 |
| `--quiet` | 关 | 不打印摘要 |

### 核心库

```python
from chainmap import scan_project

# 不传 languages = 自动启用全部已安装语言（与 CLI 默认一致）
result = scan_project("/path/to/project")
print(result.stats.languages)              # {"java": 334, "go": 0, ...}
print(result.stats.unavailable_languages)  # grammar 没装的语言，缺了会出现在这里

for chain in result.chains:
    ep = chain.endpoint
    print(ep.http_method, ep.path, ep.title)
    for node in chain.nodes:
        print(" ", node.layer, node.method_name, node.location.file)
```

## 输出结构

JSON schema 版本 `3.5`，完整字段契约见 [`docs/schema.md`](docs/schema.md)。

一次扫描产出三种粒度的文件，内容同源、`id` 一一对应：

| 文件 | 体积（3210 接口实测） | 用途 |
|---|---|---|
| `chainmap.json` | 39.9 MB | 完整契约：链路、参数、实体字段全在里面 |
| `index.json` | 1.49 MB | 接口摘要，供读不完主文件的消费方先做筛选 |
| `chains/<id>.json` | 平均 12 KB | 单条链路，按需只读一条 |

**为什么要分开**：完整文件在大项目上几十 MB，LLM agent 无法整体读入上下文。
`index.json` 只保留定位与筛选字段（不含 `nodes` 明细、参数详情、实体字段），
先读它挑出目标接口，再按 `id` 回主文件取那一条。

索引里的 `handler` 是**短类名**（`OrderController.list`），跨包同名时靠
`location`（`文件:行号`）区分。刻意不补 `handler_qualified`：正常用法是索引挑目标、
按 `id` 回主文件取详情，而主文件里 `handler_class` 本来就是限定名——把限定名再复制
一份进索引，几千条接口上多出几百 KB，收益只是省一次回主文件的读取。
若确有消费方只读索引、不回主文件，再按需补这个字段。

主文件顶层字段：

```
schema_version, project_root, stats, chains[], entities[]
```

每条 chain：

```
endpoint: {
  id, http_method, http_method_effective, http_method_source, path,
  handler_class, handler_method, language, location,
  title, description, tags[], deprecated, hidden, auth[{annotation,expr}],
  annotations[], annotation_args{}, class_annotations[], class_annotation_args{},
  entities[], duplicates[]
}
nodes[]:    { id, layer, kind, symbol, method_name, location, note, parent }
entities[]: { name, qualified_name, roles[], generic_args[], source_nodes[], at_endpoint }
warnings[]
resolved_depth
```

`http_method` 为 `ANY` 时（`@RequestMapping` 没写 method），下游看不出读写，
用 `http_method_effective` + `http_method_source`（`declared` / `annotation` /
`handler_name` / `unknown`）判断，**`http_method` 与 `id` 不变**。

`endpoint.title` / `description` / `tags` / `auth` 是从 `@Operation`、`@Tag`、
`@PreAuthorize` 和文档注释里提炼出的**接口语义信息**，让 JSON 脱离源码即可被下游理解：

```json
{
  "title": "查询处方订单信息",
  "tags": ["日志服务中心"],
  "auth": [{"annotation": "PreAuthorize", "expr": "@pms.hasPermission('log_order')"}]
}
```

注解原始键值默认保留在 `annotation_args`；嫌体积大就用 `--no-annotation-args` 关掉，
语义字段不受影响（类级的 `class_annotation_args` 也会一起置空，但 `class_annotations`
的注解名仍在）。`class_annotations` 只记录类上挂了哪些注解，不解释含义——`@Inner`
这类业务框架的自定义注解算不算免鉴权，交给下游判断。

### 字段与语言无关，值不是

四种语言共用同一套 dataclass 序列化，所以 **`chainmap.json` 的字段名、层级、数组形状
完全一致**：endpoint 21 个键、symbol 的 `param_details` 6 个键、`entities[].fields`
的 3 个键，在 Java / Go / Python / TypeScript 上逐项对齐（有回归测试盯着）。
换语言不需要换解析代码，差别只在值：

| 字段 | Java | Go | Python | TypeScript |
|---|---|---|---|---|
| `param_details` | 注解推导 | swaggo `@Param` → 函数体读取动作 | 参数默认值 / `request.*` | 参数装饰器 |
| `entities[]` + `fields` | 类字段 | `struct` + tag | 类属性 + `Field()` | class / interface 字段 |
| `annotation_args` | 注解全量键值 | `{}`（无注解概念） | 装饰器参数 | `@ApiOperation` 对象 |
| `class_annotations` | 类上的注解名 + 参数原文 | `[]`（无类级注解概念） | `[]`（暂未提取） | `[]`（暂未提取） |
| `http_method_effective` | `declared`/`annotation`/`handler_name` | `declared` | `declared` | `declared` |
| `title` / `description` | 注解 + Javadoc | `@Summary`/`@Description` → 紧邻注释 | 装饰器参数 + docstring | `@ApiOperation` + 注释 |
| `tags` | `@Tag`（类级继承） | `@Tags`（逗号分隔） | 装饰器 `tags` 参数 | `@ApiTags`（类级继承） |
| `auth` | `@PreAuthorize` 等表达式 | 鉴权中间件名 | `Depends` 鉴权依赖 | `@UseGuards` 等 |
| `symbol.doc` | Javadoc | 紧邻注释 | docstring / 上方注释 | `/** */` 注释 |
| `extends` / `implements` | 显式继承 | 空（Go 隐式实现） | bases → `extends` | → 各自字段 |

空值一律是 `""` / `[]` / `{}`，**字段永远存在**，消费方按空值处理即可，不需要
按语言分支判断字段有没有。仍会看到空值的三类情况是源码里本来就缺：Go 没写 swaggo 注解也没写注释、
Python 没写 docstring 与装饰器参数、TS 没接 `@nestjs/swagger`。

`auth` 只说明"存在这层拦截"（中间件/依赖/guard 的名字），**不等于授权结论**：
`auth=[]` 也可能是网关或全局中间件统一拦截的，判断漏洞仍要回读源码。

`nodes[].symbol.param_details[]` 是**参数结构化信息**，含参数名、类型、来源
（`body`/`query`/`path`/`header`/`cookie`/`unknown`）、校验注解、参数级说明：

```json
{ "name": "req", "type": "OrderReq", "source": "body",
  "annotations": ["RequestBody", "Valid"], "description": "", "required": true }
```

四种语言的判定依据不同（Java 看注解、Go 看函数体里的读取动作、Python 看参数默认值
与模型基类、TypeScript 看参数装饰器），判不出来一律 `unknown`，不猜。
逐语言对照表见 `docs/schema.md` 的"各语言的推导依据"。

顶层 `entities[]` 是**全项目实体定义表**（类 + 字段），一条一份；链路里的
`EntityRef` 用 `qualified_name` 回指它：

```json
{ "qualified_name": "net.x.vo.OrderReq", "name": "OrderReq", "package": "net.x.vo",
  "kind": "class", "extends": [], "fields": [{"name": "userName", "type": "String", "annotations": []}] }
```

`extends` 只给源码裸名，`extends_refs` 给解析后的限定名。要拿继承来的字段就沿链走：
按 `extends_refs[].qualified_name` 回 `entities[]` 找父类，再读它的 `fields`。
父类字段不合并展开——合并会抹掉"哪些字段是本类声明的"这条信息，且体积翻倍。

`path` 已规范化为绝对路径：方法注解无参时不再产生尾斜杠，类级漏写前导斜杠会自动补齐，
`${...}` 占位符前缀保持原样。规则与实测影响见 `docs/schema.md` 的"路径规范化"。

同一份源码扫两次，产出 JSON 逐字节等价（见 `docs/schema.md` 的"可复现性"）。

`layer` 取值：`controller` / `client` / `service` / `service_impl` / `mapper` / `handler` / `unknown`。
`kind` 取值：`real` / `framework` / `cycle`——判断节点性质请用 `kind`，不要靠 `note` 文本。
`parent` 是父节点在 `nodes` 中的索引，用于还原真实调用树（而非线性串联）。

## 测试

```bash
uv run pytest tests/ -q
```

89 条回归断言，1.4 秒跑完，覆盖接口发现、路径规范化、路由前缀解析、链路解析、实体聚合、语义字段（含 swaggo 注解）、参数结构化、实体字段、继承与泛型绑定、有效 HTTP 方法、索引与分片、静态资源过滤、schema 契约、SDK 默认行为、可复现性。

测试**只读 `tests/fixtures/` 下的通用样例**（`com.example.demo` 这类假业务）：
`java_sample` / `java_semantic` / `java_generic_bind` / `path_norm` / `entity_fields` / `schema32` / `go_sample` / `go_prefix` / `go_auth_order` / `go_swag` / `python_sample` / `py_prefix` / `ts_sample` / `ts_prefix` / `asset_filter`（共 15 组）。
本仓库不含任何真实项目源码——开发机上的 `demo/`、`demo_result*/` 已被 `.gitignore` 排除，
既不会提交，也不会进入 `uv build` 的分发包。

CI 在 ubuntu 与 windows 上跑 Python 3.10–3.13。除单元测试外还有一条 CLI 端到端冒烟：
真跑一次 `chainmap scan`，校验产物文件与 `schema_version` 都存在。

每条断言都对应一个曾经踩过的坑（注释里写明），退化了会立刻红。

## 扩展新语言

1. 在 `chainmap/adapters/` 新建适配器，继承 `LanguageAdapter`
2. 实现 `make_language()` / `queries()` / `extract_endpoints()` / `extract_symbols()` / `extract_calls()`
3. 在 `chainmap/core/pipeline.py` 的 `ALL_LANGUAGES` 与 `_OPTIONAL_ADAPTERS` 注册
4. 在 `pyproject.toml` 增加对应的 grammar 依赖

核心引擎（Scanner / Indexer / Resolver / Emitter）无需改动。

## 已知限制

- tree-sitter 无类型求解，动态语言的"接口→实现"绑定靠命名与结构启发式，可能漏报
- 跨语言调用链（如 Java Controller 调 Go 微服务）不在扫描范围内
- 接口路径合并（类级 + 方法级注解）目前支持 Spring / NestJS / FastAPI，Express 只取方法级
- MyBatis XML 中的 SQL 映射不解析（按设计止于 Mapper 接口）
- 链路只跟随后端分层组件（见 `docs/schema.md` 的"链路过滤规则"），POJO 访问器与工具类调用不产生节点；需要完整调用图时改 `resolver.COMPONENT_NAME` 词表
- 同一路由的多份源码实现（多模块重复、拷贝目录）会合并成一条记录，副本身份写进 `endpoint.duplicates`；静态扫描无法判断哪份真正被部署

## 许可

**AGPL-3.0-or-later**，见 [LICENSE](LICENSE)。


## 版本号

包版本与 schema 版本**同号**：当前 `chainmap 3.5.0` 输出 `schema_version: "3.5"`。

- schema 不变 → 只升补丁位（`3.5.1`、`3.5.2`）
- schema 新增字段或放宽约束 → 次版本同步（包 `3.6.0` / schema `3.6`）
- schema 破坏性变更（删字段、改类型、改 id 生成）→ 主版本同步（包 `4.0.0` / schema `4.0`）

这样只需要记一套号：看到包版本就知道输出格式，反之亦然。
