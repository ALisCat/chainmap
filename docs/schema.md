# chainmap 输出数据契约（JSON Schema v3.5）

本文档是 chainmap 扫描结果的**对外契约**：主文件 `chainmap.json` 承载完整信息，`index.json` 是它的轻量导航层。SDK 消费方应只依赖本文档描述的字段，不要依赖 Markdown / Mermaid 输出（那是给人看的附属品，格式不保证稳定）。

## 版本策略

- 顶层 `schema_version` 标识契约版本，当前为 `"3.5"`。`chainmap.json` 与 `index.json` 各自都带这个字段，值一致。
- **包版本与 schema 版本同号**：`chainmap 3.5.0` 输出 `schema_version: "3.5"`。schema 不变时只升补丁位（`3.5.1`），schema 增删字段时次版本同步（包 `3.6.0` / schema `3.6`），破坏性变更时主版本同步（包 `4.0.0` / schema `4.0`）。看到包版本就知道输出格式，反之亦然。
- **3.5（向后兼容：新增字段，不改旧字段）**：`Endpoint` 新增 `class_annotations` 与 `class_annotation_args`，把**类级注解及其参数原样收进 JSON**。此前除 `tags`（从类级 `@Tag`/`@Api` 继承）外，类上写的注解不进入任何字段——`@RequestMapping` 只被拿去拼路径，其余一律丢弃，例如业务框架的 `@Inner`（服务调用不鉴权）挂在 Controller 类上时，下游在 JSON 里完全看不到它。新字段只记录"源码里写了什么"，**不解读注解语义**：`@Inner` 不会进 `auth`/`hidden`，也不新增 `internal`/`skip_auth` 之类的语义标记；类级 `@RequestMapping` 仍不改变 `path`、`id` 或 `http_method_effective`。`annotations` 语义不变（仍只含方法级注解名）；`--no-annotation-args` 同时清空 `class_annotation_args`。非 Java 语言无类级注解概念，两字段恒为空数组/空对象。
- **3.4（破坏性：路径与 id 变化）**：修复三个真实项目（gin realworld、FastAPI 模板、NestJS realworld）暴露的**路由前缀丢失**——注册处只写相对路径，前缀写在调用方：
  - Go：`articles.ArticlesRegister(v1.Group("/articles"))` → 函数体 `router.GET("/:slug")`，旧产出 `/:slug`，现已拼成 `/api/articles/:slug`；
  - Python：`APIRouter(prefix="/items")` + `include_router(prefix="/shop")` + `app.include_router(api_router, prefix=settings.API_V1_STR)` 三段叠加，旧产出 `/`，现为 `/api/v1/items`；
  - TypeScript：`app.setGlobalPrefix('api')` 在 `main.ts`，旧产出 `/articles`，现为 `/api/articles`。

  **`Endpoint.path` 与 `endpoint.id` 因此改变**——这是修正错误路径，不是新增字段。另有三处收紧：测试文件（`*_test.go`/`test_*.py`/`*.spec.ts`/`*Test.java` 等）默认不扫，可用 `--include-tests` 打开；Go 的路由调用要求首个实参是字符串字面量（`db.Where().Delete()` 不再被误判成 `DELETE` 接口）；组根的 `""` 与 `"/"` 归一（不再产出 `/api/users` 与 `/api/users/` 两条）。**`auth` 也补齐了传播**：Go 沿 `Group`/`Use` 链按行号回溯，Python 认 `Depends` 的 `Annotated` 别名，TypeScript 认 module 里 `forRoutes({path, method})`。字段一个没增、没删。
  - 另有两条**只影响 Java 链路内容**的修正（不动字段、不动 id，但会改变 `nodes` 与 `resolved_depth`）：泛型实参剥离——`implements AuthService<HttpServletRequest>` 与字段 `private AuthService<HttpServletRequest> authService;` 旧版按类名查表查不到，链路停在深度 1，现剥掉 `<...>` 后能绑回实现类；工具类过滤——`COMPONENT_NAME` 为兼容 Go 的 snake_case 包名必须大小写不敏感，导致 `util.TLSSigAPIv2` 的 "APIv2" 命中 `Api` 被拉进链路，现按"util 包 + 无分层强后缀"排除（`common.util.MultiLanguageService` 这类仍保留）。实测内部项目 3210 条接口中 42 条深度增加、0 条减少，全在某个子模块。
  - **Go 的 swaggo 注解开始生效**（只填值，不动 id 与路径）：`@Summary` → `title`，`@Description` → `description`（多行续接），`@Tags` → `tags`，`@Deprecated` → `deprecated`，`@Param` → `param_details`（声明优先于函数体推断，`enums(...)`/`minimum(...)` 这类约束进 `annotations`）。此前这些注解只被原样留在 `Symbol.doc` 里，go-gin-example 的 15 个接口标题 100% 为空；现在 13 个有标题（剩下两个一个是匿名 handler、一个是源码里确实没写 `@Summary`）。语义按"包名 + 函数名"全局登记，注册处与处理器分属两个包也能取到。
- **3.3（向后兼容，不改字段）**：非 Java 适配器补齐 `ParamInfo`、`entities[]` **与接口语义字段**——Go（gin/echo/net-http）、Python（FastAPI/Flask）、TypeScript（NestJS）现在都会产出参数来源、校验注解、实体字段，以及 `title`/`description`/`tags`/`deprecated`/`hidden`/`auth`/`Symbol.doc`。**没有新增或改名任何字段，`endpoint.id` 与 `qualified_name` 生成规则未变**。升版本号的原因只有一个：在此之前，非 Java 的 `param_details=[]` / `entities=[]` / `title=""` 表示"没实现"，之后表示"确实没采到"。下游若把空值当作"无入参/无标题"，换用 3.3 判断口径才准确。判定依据见"各语言的推导依据"。
- **3.2（向后兼容）**：新增 `Endpoint.http_method_effective` / `http_method_source`（`@RequestMapping` 不写 method 时下游无法判断读写）；新增 `EntityDef.extends_refs`（继承父类的限定名，解决"344 个实体继承 `BaseEntity` 却关联不上"）；新增 `index.json` 索引文件与 `<out>/chains/<id>.json` 分片（CLI：`--no-index`、`--split-by-endpoint`）。`http_method` 与 `endpoint.id` 均未改动。
- **3.1（向后兼容）**：新增顶层 `entities[]`（全项目实体定义 + 字段清单）、`Symbol.param_details[]`（参数名/类型/来源/校验注解/说明）、`EntityRef.qualified_name` 与 `EntitySummary.qualified_name`、`ScanStats.entities_indexed`。目的：让下游能识别**输入面**（参数从 body 还是 query 来、有没有校验）和**数据结构**（`OrderReqVo` 里到底有哪些字段），不必重新解析源码。CLI 新增 `--no-entity-fields`。另修复产出不可复现的问题（见"可复现性"）。
- **3.0（破坏性）**：`Endpoint.path` 改为规范化路径，**同时改变了部分 `endpoint.id`**。旧产物里 19.4% 的接口 id 会变，若外部系统持久化过 id，需按本版重建。规则见下方"路径规范化"。另新增 `ScanStats.unavailable_languages`；SDK `scan_project()` 不传 `languages` 时改为加载全部已安装语言（原为只加载 Java）。
- **2.2（向后兼容）**：`Endpoint` 新增接口语义字段 `title` / `description` / `tags` / `deprecated` / `hidden` / `auth` / `annotation_args`；`Symbol` 新增 `doc`。目的是让 JSON 自身携带"这个接口干什么、归哪个分组、要什么权限"，消费方不必回读源码。CLI 新增 `--no-annotation-args` 可关闭 `annotation_args` 以减小体积。
- **2.1**：新增 `Endpoint.duplicates`（同一接口的多份源码实现位置）；`ScanStats` 新增 `ignored_dirs` 与 `endpoints_merged`；新增 `ChainNode.layer = "client"`（远程调用客户端）；链路默认只跟随后端分层组件，POJO 访问器与工具类调用不再进入节点。
- **2.0**：`Chain.entities` 改为接口级聚合，`EntityRef` 拆为节点级 `EntityRef` 与链路级 `EntitySummary`。
- **1.1**：新增 `ChainNode.id`、`ChainNode.kind`、`EntityRef.source_node`；`endpoint.id` 算法变更。
- **破坏性变更**（删除字段、改变字段语义、改变 id 算法）必定升主版本号。
- **新增字段**只升次版本号，旧消费方忽略未知字段即可正常工作。
- 消费方应在入口处校验 `schema_version`，不匹配时明确报错，不要静默解析。

## 可复现性（v3.1 修复）

同一份源码、同一份参数，扫描两次产出的 JSON **逐字节等价**。这是数据契约的前提——产出物要喂给下游工具，不可复现等于不可信。

修复前存在真实的不可复现问题：tree-sitter 的 `QueryCursor.captures()` 不保证匹配顺序，实测同一文件连续提取三次，产出的类顺序各不相同，导致：

- 同一 `qualified_name` 有多份定义时（同文件多个同名嵌套类），去重保留哪一份随机；
- 链路同层节点的先后顺序随机漂移。

现在所有 query 结果统一按 `(start_byte, end_byte)` 排序，跨进程也稳定。

## 文件组成：主文件 + 索引 + 分片（v3.2）

一次扫描可产出三种粒度的 JSON，内容同源、`id` 一一对应（实测 3210 个接口）：

| 文件 | 体积 | 用途 |
|---|---|---|
| `chainmap.json` | 39.9 MB | 完整契约：链路、参数、实体字段全在里面 |
| `index.json` | 1.49 MB（3.7%） | 接口摘要，供读不完主文件的消费方先做筛选 |
| `chains/<id>.json` | 平均 12 KB | 单条链路，按需只读一条（需 `--split-by-endpoint`） |

设索引的原因很直接：完整文件在大项目上几十 MB，任何 LLM agent 都无法整体读入上下文。
索引只保留"定位与筛选"字段，**不含** `nodes` 明细、`param_details`、实体字段，
消费方先读索引挑目标，再按 `id` 回主文件取那一条。

### index.json 结构

```json
{
  "schema_version": "3.5",
  "source": "chainmap.json",
  "project_root": "/abs/path",
  "count": 3210,
  "endpoints": [ { } ]
}
```

`endpoints[]` 条目字段：

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | str | 与主文件 `chains[].endpoint.id` 相同，回指主键 |
| `http_method` | str | 同主文件；`ANY` 表示注解未声明方法 |
| `http_method_effective` | str | 推断出的真实方法（见下方取值优先级） |
| `path` | str | 路由路径 |
| `title` | str | 接口标题 |
| `handler` | str | `类简名.方法名`；完整包路径见 `location` |
| `language` | str | 语言 |
| `tags` | str[] | 业务分组 |
| `auth` | str[] | 权限表达式原文（纯字符串，不含注解名） |
| `entities` | str[] | 链路涉及的实体名（链路级聚合，不是接口声明处那几个） |
| `nodes` | int | 节点**数量**；明细只在主文件里 |
| `depth` | int | 解析深度 |
| `location` | str | `file:line`，可直接跳源码 |

索引为紧凑 JSON（无缩进）以压体积；主文件为缩进 2 便于人工阅读。

### chains/<id>.json 结构

```json
{
  "schema_version": "3.5",
  "source": "chainmap.json",
  "endpoint_id": "<id>",
  "chain": { }
}
```

`chain` 与主文件 `chains[]` 中那一条**逐字段相等**（有测试守着），只多 `endpoint_id` 一个键用于自校验。

## 顶层结构

```
ScanResult
├── schema_version : str
├── project_root   : str           # 扫描时的绝对路径
├── chains         : Chain[]
├── entities       : EntityDef[]   # 3.1 新增：全项目实体定义，一条一份
└── stats          : ScanStats
```

### ScanStats

| 字段 | 类型 | 说明 |
|---|---|---|
| `files_scanned` | int | 成功解析的源码文件数 |
| `files_failed` | int | 解析失败的文件数 |
| `symbols_indexed` | int | 全局符号索引条目数 |
| `endpoints_found` | int | 去重后的接口数（等于 `len(chains)`） |
| `chains_built` | int | 构建完成的链路数（通常等于 endpoints_found） |
| `languages` | object[str, int] | 各语言的文件数，如 `{"java": 334}` |
| `ignored_dirs` | str[] | **2.1 新增**：被跳过的备份/拷贝目录相对路径（`target`/`.git` 这类预期内目录不记） |
| `endpoints_merged` | int | **2.1 新增**：因同路由同处理器被合并掉的重复接口记录数 |
| `unavailable_languages` | str[] | **3.0 新增**：自动模式下因 grammar 未安装而**未启用**的语言。非空时说明结果里缺这个语言的接口，不要当成"项目里没有" |
| `entities_indexed` | int | **3.1 新增**：顶层 `entities[]` 的条目数，等于 `len(entities)` |

## Chain（一条接口链路）

| 字段 | 类型 | 说明 |
|---|---|---|
| `endpoint` | Endpoint | 接口入口元数据 |
| `nodes` | ChainNode[] | 链路节点，见下方索引语义 |
| `entities` | EntitySummary[] | **接口级聚合**：一个实体名只出现一次，来源用数组表达，见下方 |
| `warnings` | str[] | 人类可读的告警文本，**不要用于程序判断** |
| `resolved_depth` | int | 实际构建的节点总数（等于 `len(nodes)`） |

### 索引语义（重要）

`nodes` 是**广度展开的扁平数组**，不是嵌套树。节点间关系靠索引表达：

- `ChainNode.parent`：父节点在 `nodes` 中的**数组下标**，根节点（接口入口）为 `null`。
- `EntitySummary.source_nodes`：实体出现过的**所有节点下标**数组；空数组且 `at_endpoint=true` 表示只出现在接口声明处。

消费方重建树时，按 `parent` 分组即可，不要依赖数组顺序推断父子关系。

## Endpoint（接口入口）

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | str | 12 位十六进制稳定 id，算法见下方 |
| `http_method` | str | `GET` / `POST` / `ANY` 等。`ANY` 表示 `@RequestMapping` 未声明 method |
| `http_method_effective` | str | **3.2 新增**：推断出的真实方法，取值优先级见下方 |
| `http_method_source` | str | **3.2 新增**：推断来源 `declared` / `annotation` / `handler_name` / `unknown` |
| `path` | str | 路由路径，**已规范化**，规则见下方"路径规范化" |
| `handler_class` | str | 处理器类限定名（Go 包名为非 Java 时退化为文件名） |
| `handler_method` | str | 处理方法名 |
| `language` | str | `java` / `go` / `python` / `typescript` |
| `location` | Location | 源码位置 |
| `title` | str | **2.2 新增**：接口标题（一句话），见下方"接口语义字段" |
| `description` | str | **2.2 新增**：接口详细说明 |
| `tags` | str[] | **2.2 新增**：业务分组，类级 `@Tag` 向方法继承 |
| `deprecated` | bool | **2.2 新增**：是否标注废弃 |
| `hidden` | bool | **2.2 新增**：是否在接口文档中隐藏（不等于不可访问） |
| `auth` | object[] | **2.2 新增**：权限要求，`[{annotation, expr}]` |
| `annotations` | str[] | 方法上的注解名（不含 `@`），保持 v2.1 语义不变 |
| `annotation_args` | object | **2.2 新增**：注解原始键值 `{注解名小写: {参数: 值}}`，可被 CLI 关闭 |
| `class_annotations` | str[] | **3.5 新增**：声明该接口的**类**上的注解名（不含 `@`，按源码顺序）。只记原文不解读语义；Go 恒为空数组 |
| `class_annotation_args` | object | **3.5 新增**：类级注解原始键值，形状同 `annotation_args`，同样受 `--no-annotation-args` 控制 |
| `entities` | EntityRef[] | 接口声明处直接出现的实体（节点级引用，无来源字段） |
| `duplicates` | object[] | **2.1 新增**：同一接口的其它源码实现位置（见下方"重复实现"） |

### 接口语义字段（v2.2）

这批字段用来回答"这个接口是干什么的"，让 JSON 脱离源码即可被下游系统理解。**取值优先级是契约的一部分**，跨项目可比性依赖它，消费方不要另立规则：

| 字段 | 取值顺序 |
|---|---|
| `title` | `@Operation.summary` → `@ApiOperation.value` → 文档注释首个正文行 → `""` |
| `description` | `@Operation.description` → `@ApiOperation.notes` → 文档注释其余正文行 → `""` |
| `tags` | 方法级 `@Tag.name` / `@Api.tags` → 类级同名注解（仅当方法级为空时继承） |
| `deprecated` | 存在 `@Deprecated`，或 `@Operation.deprecated = true` |
| `hidden` | 存在 `@ApiIgnore` / `@Hidden`，或 `@Operation.hidden = true` |
| `auth` | 逐一收集 `@PreAuthorize` / `@PostAuthorize` / `@Secured` / `@RolesAllowed` / `@RequiresPermissions` / `@RequiresRoles` / `@PermissionCheck` 的表达式原文 |

示例：

```json
{
  "title": "查询处方订单信息",
  "description": "分页查询处方数据",
  "tags": ["日志服务中心"],
  "deprecated": false,
  "hidden": false,
  "auth": [{"annotation": "PreAuthorize", "expr": "@pms.hasPermission('log_order')"}],
  "annotations": ["PostMapping", "PreAuthorize", "Operation"],
  "annotation_args": {
    "postmapping": {"value": "/order"},
    "preauthorize": {"value": "@pms.hasPermission('log_order')"},
    "operation": {"summary": "查询处方订单信息", "description": "分页查询处方数据"}
  },
  "class_annotations": ["RestController", "RequestMapping", "Inner"],
  "class_annotation_args": {
    "requestmapping": {"value": "/order"},
    "inner": {}
  }
}
```

使用须知：

- `title` / `description` 为 `""` 表示**源码里确实没写说明**（既没有 `@Operation` 也没有文档注释），不是解析失败。真实项目覆盖率通常在 90% 上下，剩余部分是确实没写注释的接口。
- `auth` 只收**声明式**权限注解。方法体内手工写的 `if (!hasPerm(...)) throw ...` 静态扫描无法识别，`auth` 为空不代表没有鉴权。
- `annotation_args` 的值：字面量去引号；数组展开为 `list`；**非字面量（`RequestMethod.POST`、`Constants.PREFIX`）保留源码原文**，工具不做常量求值。
- `class_annotations` / `class_annotation_args` **只记录类上写了什么，不解释含义**：`@Inner` 出现在这里不代表工具判定它"免鉴权"，只代表源码里挂了它。类级注解与方法级注解分开两份，不合并——下游需要合并时自行合并，但请保留来源层次（`@Inner` 挂在类上对整类生效，挂在方法上只对该方法生效）。
- 关闭方式：`chainmap scan <path> --no-annotation-args`。关闭后 `annotation_args` 与 `class_annotation_args` 均为 `{}`（字段保留、形状不变），`title`/`description`/`tags`/`auth` 等已提炼字段以及 `annotations`/`class_annotations` 不受影响。大项目实测体积从 24.6 MB 降到 23.7 MB。
- **非 Java 语言的取值顺序**见「各语言的推导依据」。Go 的 swaggo 注解（`@Summary`/`@Description`/`@Tags`/`@Deprecated`）在 v3.4 起生效：注册处与处理器分属两个文件、两个包时也能取到，因为语义按"包名 + 函数名"全局登记，等所有文件解析完再回填。
- **`@RequestMapping` 的 `http_method` 仍为 `ANY`**（v2.1 行为，未变）。若要区分实际方法，读 `annotation_args.requestmapping.method`（值为 `RequestMethod.POST` 这类源码原文）。这一项保持不变是为了不改变 `endpoint.id`，避免历史产物失效。

### 路径规范化（v3.0）

`path` 是类级路由与方法级注解路由拼接的结果，按以下规则规范化。这些规则都来自真实项目里出现过的写法：

| 源码写法 | 规范化结果 | 说明 |
|---|---|---|
| `@RequestMapping("/api/users")` + `@GetMapping("/{id}")` | `/api/users/{id}` | 常规拼接 |
| `@RequestMapping("/api/users")` + `@PostMapping`（无参） | `/api/users` | **v3.0 修正**：原先是 `/api/users/`，Spring 实际路由不带尾斜杠 |
| `@RequestMapping("admin/count")` + `@GetMapping("/list")` | `/admin/count/list` | **v3.0 修正**：类级漏写前导斜杠时补上，保证 path 是绝对路径 |
| `@RequestMapping("/admin/count")` + `@PostMapping("/")` | `/admin/count/` | 方法级显式写 `/` 时**保留**尾斜杠，尊重源码本意 |
| `@RequestMapping("${oss.http.prefix:}/oss")` + `@GetMapping("/bucket")` | `${oss.http.prefix:}/oss/bucket` | **不做前导斜杠补全**：前缀由配置决定，可能是 `http://host:port`，补 `/` 会拼出错误路径 |

内部 Java 项目实测：3210 个接口中 622 条（19.4%）的 `path` 被规范化，其余不变；接口总数与处理器集合零变化，因此**这条改动只改格式、不改识别结果**。

> ⚠️ 破坏性影响：`endpoint.id` 由 `path` 推导，上述 622 条接口的 id 在 v3.0 中发生了变化。若下游持久化过 id，需重建；若只做一次性分析，直接使用新产物即可。


### 路由前缀解析（v3.4）

Java 的类级 `@RequestMapping` 与方法级注解在同一个类里，拼一次就够。三种非 Java 语言不是这样——**注册处只写相对路径，前缀写在别处**，只看注册行会得到一条根本不存在的路径：

| 语言 | 前缀写在哪 | 源码写法 | 旧产出（错） | 现在 |
|---|---|---|---|---|
| Go | 调用方 `Group` 链上 | `articles.ArticlesRegister(v1.Group("/articles"))` → 函数体 `router.GET("/:slug")` | `/:slug` | `/api/articles/:slug` |
| Python | `APIRouter` + `include_router` + 常量 | `APIRouter(prefix="/items")`、`include_router(orders.router, prefix="/shop")`、`app.include_router(api_router, prefix=settings.API_V1_STR)` | `/` | `/api/v1/shop/orders` |
| TypeScript | `main.ts` 的 bootstrap | `app.setGlobalPrefix('api')` + `@Controller('orders')` + `@Get(':id')` | `/orders/:id` | `/api/orders/:id` |

解法统一是**两阶段**：`extract_endpoints` 只记相对路径，等所有文件解析完，`adapter.finalize()` 再反向求值前缀。必须两阶段是因为前缀可能定义在另一个文件里（Go 的 `main` 调 `articles` 包、Python 的 `settings.API_V1_STR` 在 `config.py`、TS 的 `main.ts`）。字段清单里加了 `LanguageAdapter.finalize()` 钩子，pipeline 在去重之前调用一次。

三个落地约束：

- **前缀求不出就留相对路径**，不猜。Python 的 `prefix=SOME_UNKNOWN_CONST` 解析失败时返回空串，宁可路径短一截，也不编一个假前缀；
- **同一注册函数被多个前缀调用时产出多条**。`ArticlesRegister(v1.Group("/articles"))` 和测试里的 `ArticlesRegister(r.Group("/api/articles"))` 是两条真实路由，合并会丢接口；
- **组根的 `""` 与 `"/"` 归一**。gin 的 `router.POST("")`、NestJS 的 `@Post('/')`、FastAPI 的 `@router.get("/")` 都映射到组根，不归一就会产出 `/api/users` 与 `/api/users/` 两条重复。

> ⚠️ 破坏性影响：`path` 变了，`endpoint.id` 也随之变。这不是格式调整，而是**原先是错的路径**。若下游持久化过非 Java 项目的 id，需按 3.4 重建。


### 测试代码默认不扫（v3.4）

被测项目里的测试文件会注册路由：gin 的 realworld 示例把整套路由抄进了 `articles/unit_test.go`，产出 `GET /test`、`POST /users` 这种根本不对外暴露的"接口"，还和真实的 `/api/users` 混在一起。

默认跳过：`*_test.go`、`test_*.py`、`*_test.py`、`conftest.py`、`*.spec.ts`/`*.test.ts`/`*.e2e-spec.ts`、`*Test.java`/`*Tests.java`、`*_spec.rb`。`--include-tests` 可打开（排查测试里的路由冲突时会用到）。

刻意**只按文件名判定，不按目录名**——`test/` 目录里放生产代码的项目并不少。也刻意**不匹配 `*IT.java`**：大小写不敏感时 `IT` 会命中 `Unit`、`Kit`、`Audit`、`Limit` 这类正常类名，误杀面远大于收益。

内部 Java 项目实测：接口 3210 条与 id 集合**完全不变**；实体 7688 → 7660，少掉的 28 个逐个核对全是 `src/test/java` 下的测试类。


### 有效 HTTP 方法（v3.2）

`@RequestMapping` 不写 `method` 时，`http_method` 是 `ANY`——下游拿到它就分不清这个接口是读还是写，而这恰恰是安全分析最基本的一维。

`http_method_effective` 提供推断结果，`http_method_source` 说明推断依据：

| `http_method_source` | 取值依据 | 可信度 |
|---|---|---|
| `declared` | 注解本身就是具体方法（`@GetMapping` 等） | 确定 |
| `annotation` | `@RequestMapping(method = RequestMethod.XXX)` 的 `method` 参数 | 确定 |
| `handler_name` | 处理器方法名前缀（`get`/`list`/`query` → GET，`add`/`save`/`update`/`delete` → POST） | 启发式 |
| `unknown` | 推不出，`http_method_effective` 保持 `ANY` | 无结论 |

**`http_method` 与 `endpoint.id` 一律不变**——改它们会让全部历史产物失效。要判断读写请优先读 `http_method_effective`；`unknown` 时按需人工确认，不要当成读操作。

实测内部 Java 项目：137 条 `ANY` 接口中，89 条由 `method` 参数确定、24 条由方法名推断、24 条推不出（`greeting`、`receiveHeartBeat` 这类）。

⚠️ `annotation_args` 被 `--no-annotation-args` 关闭时，`annotation` 这一档失效，只能靠方法名，`handler_name` / `unknown` 的比例会上升。


### 重复实现（v2.1）

同一个 `(http_method, path, handler_class, handler_method)` 在大项目里常有多份源码：多模块重复实现（如 `module-a` 与 `module-b` 各有一份同名 Controller）、或整目录拷贝残留。工具会**合并成一条记录**，其余位置写进 `duplicates`：

```json
"duplicates": [
  {
    "file": "service-a/service-a-web/src/main/java/.../FrontController.java",
    "line": 38,
    "column": 5,
    "handler_method": "transfer",
    "id": "f345370360cb"
  }
]
```

- 保证 `endpoint.id` **全局唯一**，可以直接当主键。
- `duplicates` 非空说明这条路由在项目里有多份实现；静态扫描无法判断哪份会被部署，需要结合构建配置人工确认。
- 备份/拷贝目录（目录名含「副本」「copy」「backup」「bak」）默认直接跳过，不参与扫描，被跳过的目录列在 `stats.ignored_dirs`。

### 链路过滤规则（v2.1）

`nodes` 只包含**后端分层组件**之间的调用，判定依据是所属类的命名特征（`Service`/`Impl`/`Mapper`/`Repository`/`Repo`/`Dao`/`Feign`/`Client`/`Manager`/`Handler`/`Controller`/`Api`/`Facade`/`Gateway`/`Biz`/`Provider`/`Store`/`Interceptor`/`Aspect`/`Endpoint`）。以下调用不产生节点：

| 被排除 | 原因 |
|---|---|
| POJO/DTO/VO 的 `get`/`set`/`is` 访问器 | 属性读写不是业务依赖，曾占大项目节点的一半以上 |
| 工具类（`StringUtils`、`CollectionUtils` 等） | 同上 |
| 不在词表内的普通类 | 无法确认是分层组件，宁可漏报不误报 |
| util/utils/helper 包里**没有分层强后缀**的类（v3.4） | 词表匹配是大小写不敏感的（Go 需要），`TLSSigAPIv2` 的 "APIv2" 会命中 `Api`。util 包里以 `Service`/`Mapper`/`Repository`/`Dao`/`Feign`/`Controller`/`Facade`/`Gateway`/`Impl` 结尾的仍算组件 |

消费方若要完整调用图（含 POJO），需要改 `COMPONENT_NAME` 词表，这是有意留的可调点。

### 泛型实参的剥离（v3.4）

Java 的 `implements AuthService<HttpServletRequest>` 与字段声明 `private AuthService<HttpServletRequest> authService;` 都带泛型实参。类名查表是按裸类名做的，不剥 `<...>` 就查不到——接口绑不到实现类、字段类型解析成 `AuthService<HttpServletRequest>` 这个"不存在的类名"，链路在"调接口方法"这一跳直接断掉。工具剥掉实参后按裸名绑定，**不对实参类型做任何推断**：

- 泛型接口有多个实现时，**每个实现各出一条分支**（某开源后台项目的 `/auth/check` 同时列出 `FakeAuthServiceImpl` 与 `SimpleWebAuthServiceImpl`）。哪个 bean 生效由运行时 `@Conditional` 决定，静态扫描无法判断，也不做猜测。
- 只处理 `<...>`。数组 `Foo[]`、可变参数 `Foo...` 不在剥离范围内（这两类在字段声明里少见，遇到会退化成"查不到"，不会错配）。

### endpoint.id 算法（v1.1 变更）

```
id = sha1(f"{HTTP_METHOD.upper()}|{path}|{handler_qualified_name}")[:12]
```

**v1.0 只用 handler 限定名哈希**，导致同一方法映射多个路由时 id 撞车（真实项目 415 接口出现 4 例重复）。v1.1 把 HTTP 方法和路径纳入哈希后消除撞车。

> ⚠️ 这是 v1.1 的**破坏性变更**：v1.0 生成的 id 与 v1.1 不通用。若消费方持久化了旧 id，升级后需重新拉取全量数据。

## ChainNode（链路节点）

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | str | 12 位稳定 id：`sha1(f"{endpoint.id}|{index}|{qualified_name}")[:12]`；占位节点用显示名兜底 |
| `layer` | str | 架构层级，取值见下 |
| `kind` | str | **节点性质**，取值见下，消费方应优先用此字段判断 |
| `symbol` | Symbol \| null | 解析到的符号；未解析到声明时为 `null` |
| `method_name` | str | 显示用方法名（占位节点会带 `() [框架方法]` 后缀） |
| `location` | Location \| null | 源码位置 |
| `note` | str | 人类可读备注，**不要用于程序判断** |
| `parent` | int \| null | 父节点数组下标，根为 `null` |

### `kind` 枚举（v1.1 新增）

| 值 | 含义 | 消费方建议处理 |
|---|---|---|
| `real` | 源码中真实存在的方法/声明 | 正常纳入链路分析 |
| `framework` | 框架方法占位（如 MyBatis-Plus `page()`，源码外） | 可过滤；它是"链路到此为止"的标记，不是真实方法 |
| `cycle` | 循环引用截断节点 | 可过滤；表示调用图存在环，该分支已终止 |

历史版本中这三类的区别只体现在 `method_name` 的 `[框架方法]` 后缀和 `note` 中文文本里，消费方只能做字符串匹配——v1.1 起请改用 `kind`。

### `layer` 枚举

`controller` / `client` / `service` / `service_impl` / `mapper` / `handler` / `unknown`。

- `client`（v2.1 新增）：远程调用客户端（Feign / RestTemplate 封装）。这类方法常带 `@PostMapping` 等注解，但它是**调用别人**的出口，不是本服务的入口，因此单独成层。
- 注意 `layer` 是**启发式推断**（基于类名/注解关键词），不是精确的类型系统结果；`kind` 才是精确的节点性质判断依据。

### Symbol

| 字段 | 类型 | 说明 |
|---|---|---|
| `kind` | str | `class` / `interface` / `method` / `function` / `field` / `enum` |
| `name` | str | 简单名 |
| `qualified_name` | str | 限定名，如 `com.x.ServiceImpl.findById` |
| `language` | str | 语言 |
| `location` | Location | 源码位置 |
| `declared_type` | str | 声明类型（字段用） |
| `annotations` | str[] | 注解名 |
| `implements` | str[] | 实现的接口名 |
| `extends` | str[] | 继承的父类名 |
| `params` | str[] | 参数类型名列表（保持旧形状，只有类型） |
| `param_details` | ParamInfo[] | **3.1 新增**：参数结构化详情，见下方"参数结构化" |
| `return_type` | str | 返回类型名 |
| `entities` | EntityRef[] | 该符号签名中的实体（节点级引用，天然属于本符号） |
| `doc` | str | **2.2 新增**：声明上方的文档注释原文（Javadoc / docstring），已剥离 `/** */` 与行首 `*`；`@param`/`@return` 等标签行原样保留。声明与注释之间允许隔空行（Java 只对 `/** */` 放宽，且中间不能夹代码或标点） |

### 参数结构化（v3.1）

方法参数的 `ParamInfo`：

| 字段 | 类型 | 说明 |
|---|---|---|
| `name` | str | 参数名（`req` / `page`），不是类型名 |
| `type` | str | 类型原文，如 `OrderReq` / `List<String>` |
| `source` | str | 参数来源，见下表 |
| `annotations` | str[] | 参数上的注解名，**含校验注解**（`Valid` / `NotNull` / `Size` / `Pattern`…） |
| `description` | str | 参数级说明：`@Parameter(description)` > `@ApiParam(value)`；无则 `""` |
| `required` | bool | 是否必填。只有显式 `required=false` 或带 `defaultValue` 才为 `false` |

`source` 取值（由参数注解推导，**推导不出就是 `unknown`，不猜**）：

| 取值 | 触发条件 |
|---|---|
| `body` | `@RequestBody`、`@RequestPart`；无注解的 `MultipartFile` |
| `query` | `@RequestParam`、`@ModelAttribute`；无注解的简单类型（`String`/`int`/`Long`/`BigDecimal`/`Date` 等） |
| `path` | `@PathVariable` |
| `header` | `@RequestHeader` |
| `cookie` | `@CookieValue` |
| `form` | `@ModelAttribute` 用于表单绑定的情形 |
| `unknown` | 复杂类型且无来源注解——Spring 的绑定方式取决于 `Content-Type`，静态扫描看不出来 |

```json
"param_details": [
  { "name": "req", "type": "OrderReq", "source": "body",
    "annotations": ["RequestBody", "Valid"], "description": "", "required": true },
  { "name": "page", "type": "int", "source": "query",
    "annotations": ["RequestParam"], "description": "页码", "required": false }
]
```

> 实测内部 Java 项目：3210 个接口共 4410 个入口参数，其中 `body` 1232、`query` 1760、`path` 288、`header` 17、`unknown` 1113；带校验注解的参数 764 个。

### 各语言的推导依据（v3.3）

`source` 的判定随语言不同，因为"绑定方式"在各框架里的表达位置不一样。共同原则不变：**能确认才写，确认不了就 `unknown`**。

| 语言 | 判定依据 | 说明 |
|---|---|---|
| Java / Spring | 参数注解：`@RequestBody` / `@RequestParam` / `@PathVariable` / `@RequestHeader` / `@CookieValue` / `@RequestPart` | 无注解时按简单类型推 `query`，复杂类型留 `unknown`（绑定方式取决于 `Content-Type`） |
| Go / gin、echo、net/http | **`@Param` 声明优先**（swaggo，v3.4）；没有声明时退回**函数体里的读取动作**：`c.Param` → `path`，`c.Query`/`DefaultQuery` → `query`，`c.PostForm`/`FormValue` → `form`，`c.ShouldBindJSON`/`Bind` → `body`，`c.GetHeader` → `header`，`c.Cookie` → `cookie`，`mux.Vars(r)["id"]` → `path` | Go 的签名里只有框架句柄，**签名参数一条都不登记**（`w`/`r`/`c` 不是输入面）。绑定类调用的类型从 `var req Req` 回查，查不到留空。swaggo 的 `@Param name location type required "desc"` 是**对外契约**，与实现冲突时以声明为准，实现读法留在 `annotations` 里（能看出文档与代码已脱节）；`formData` → `form`，不认识的位置留 `unknown` |
| Python / FastAPI | 参数默认值：`Query()` → `query`，`Path()` → `path`，`Body()` → `body`，`Header()` → `header`，`Cookie()` → `cookie`，`Form()`/`File()` → `form`；路径模板 `{id}` → `path`；本文件内继承 `BaseModel`/`SQLModel` 的类型 → `body`；其余标量 → `query` | `Body(...)` 记 `required=true`，`Body(None)` 记 `false`；`description=` 进 `description`。**跨文件的 pydantic 模型无法确认**，落 `unknown` 而不是猜 `query` |
| Python / Flask | 函数体内的 `request.args` → `query`、`request.form`/`files` → `form`、`request.json`/`get_json()` → `body`、`request.headers` → `header`、`request.cookies` → `cookie`；`<int:id>` → `path` | 只登记能取到字段名的读取；把整个 `request` 传给下游服务的写法不登记 |
| TypeScript / NestJS | 参数装饰器：`@Param` → `path`，`@Query` → `query`，`@Body` → `body`，`@Headers`/`@Header` → `header`，`@Cookie`/`@Session` → `cookie`，`@UploadedFile(s)` → `form`；路径模板 `:id` → `path` | `@Req`/`@Res`/`@Ip` 注入的是框架对象，**不登记为参数**；`param?: T` 记 `required=false` |

实体字段同理（`entities[].fields`）：

| 语言 | 字段来源 | `annotations` 放什么 |
|---|---|---|
| Java | 类体内的 `field_declaration`，排除 `static` | 字段注解名（`NotNull` / `JsonFormat`…） |
| Go | `struct` 的 `field_declaration`，排除未导出字段 | struct tag 按空格拆开，如 `json:"name,omitempty"`、`binding:"required,max=20"` |
| Python | 类体内的 `name: type [= 默认值]` | `Field(...)` / `Annotated(...)` 原文（截断 80 字符），含 `max_length`、`regex` 等约束 |
| TypeScript | `class` 的 `public_field_definition` 与 `interface` 的 `property_signature` | 字段装饰器原文（`IsString()`、`MaxLength(20)`） |

`kind` 的对应关系：Go 的 `struct` → `class`，`interface` → `interface`；Python 继承 `Enum`/`StrEnum`/`IntEnum` → `enum`，其余 → `class`；TypeScript 按声明形式。构造函数注入（`constructor(private svc: Svc)`）是依赖不是数据，不计入字段。

接口语义（`title` / `description` / `tags` / `deprecated` / `hidden` / `auth` / `Symbol.doc`）同样四种语言都填，依据不同：

| 语言 | 标题 / 说明 | `tags` | `deprecated` | `hidden` | `auth` |
|---|---|---|---|---|---|
| Java / Spring | `@Operation.summary` > `@ApiOperation.value` > Javadoc 首行；说明取 `@Operation.description` > Javadoc 其余行 | `@Tag`（类级继承） | `@Deprecated` | `@Hidden` / `@ApiIgnore` | `@PreAuthorize` 等注解的表达式 |
| Go | 函数正上方紧邻注释首行（首词等于函数名时剥掉）；其余行为说明 | 无对应概念，恒为空 | 注释含 `Deprecated:` | 恒为 `false` | 路由组 `Group`/`Use` 与注册处内联的中间件，**只认名字含鉴权语义的**（`AuthMiddleware` 收，`LoggerMiddleware` 不收） |
| Python / FastAPI | 装饰器 `summary` 参数 > docstring 首行；说明取 `description` 参数 > docstring 其余行 | 装饰器 `tags` 参数 | 装饰器 `deprecated=True` 或注释含 `Deprecated` | `include_in_schema=False` | `Depends(...)` 依赖名与装饰器名含鉴权语义（`get_current_user` 收，`get_db` 不收） |
| TypeScript / NestJS | `@ApiOperation({summary})` > 上方 `/** */` 注释首行；说明取 `{description}` > 注释其余行 | `@ApiTags`（类级向方法继承） | `@ApiOperation({deprecated:true})` 或注释含 `@deprecated` | `@ApiExcludeEndpoint` / `@ApiExcludeController` | `@UseGuards(...)`、`@ApiBearerAuth()` 等 |

注释原文统一进 `Symbol.doc`，已剥掉 `//`、`/** */`、行首 `*` 与三引号——四种语言洗出来是同一形状的正文。
Java 的 Javadoc 与声明之间允许隔着纯空行（只对 `/** */` 生效；普通 `/* */` 隔空行不认领，避免把注释掉的代码当文档）。
`annotation_args` 放"框架声明的原始键值"：Java 放注解参数，Python 放装饰器参数，TypeScript 放 `@ApiOperation` 的对象；Go 没有注解概念，恒为 `{}`。

## 实体字段清单（v3.1）

`entities[]` 是**全项目一份**的实体定义表，不在每条链路里重复。`chains[].endpoint.entities[]`、`nodes[].symbol.entities[]`、`chains[].entities[]` 里的引用通过 `qualified_name` 回指这里。

| 字段 | 类型 | 说明 |
|---|---|---|
| `qualified_name` | str | 限定名，如 `com.example.admin.api.vo.OrderReq`，**实体主键** |
| `name` | str | 简单名 |
| `package` | str | 包名（Go 为目录，Python 为模块路径） |
| `kind` | str | `class` / `interface` / `enum` |
| `language` | str | 语言 |
| `extends` | str[] | 父类名（源码裸名，形状未变）。**父类字段不展开**，需要时按 `extends_refs` 查 `entities[]` |
| `extends_refs` | object[] | **3.2 新增**：与 `extends` 一一对应的 `[{name, qualified_name}]`，解析不出时 `qualified_name` 为空串 |
| `implements` | str[] | 实现的接口名 |
| `fields` | FieldInfo[] | 本类声明的实例字段，见下 |
| `location` | Location | 类声明位置 |

`FieldInfo`：`{ name, type, annotations[] }`。

规则与边界：

- **只收本类声明的字段**。父类字段不合并：静态扫描无法确定父类是否在扫描范围内，静默合并会给出"字段不全"的假象。
- **`static` 字段排除**。`serialVersionUID`、常量表不是实体数据结构，实测剔除了 1384 个。
- **同名不同包按三档解析**（写回 `EntityRef.qualified_name`）：全局唯一 → 直接采用；多个候选但恰好一个与引用方同包 → 采用同包；仍有歧义 → **留空**，不张冠李戴。
- **`qualified_name` 为空是正常结果**，表示"解析不出来"，常见于框架类型（`HttpServletRequest`）、泛型变量（`T`）、未在扫描范围内的外部依赖。实测解析率：接口级引用 88.8%，节点级 84.0%，未解析的基本都是框架类型。
- **`--no-entity-fields`**：清空 `entities[].fields`，条目与限定名保留，形状不变。实测体积 39.4 MB → 33.3 MB。

**继承怎么用**（v3.2）：`extends` 只给源码裸名，`extends_refs` 给解析后的限定名。下游要拿继承来的字段，自己沿链走：

```json
// MsgTemplateVo 的一条
{ "qualified_name": "net.x.agent.api.vo.MsgTemplateVo",
  "extends": ["BaseEntity"],
  "extends_refs": [{"name": "BaseEntity",
                    "qualified_name": "net.x.common.mybatis.base.BaseEntity"}],
  "fields": [{"name": "templateCode", "type": "String"}] }
// 按 extends_refs[0].qualified_name 回 entities[] 找到 BaseEntity：
// fields = [createBy, createTime, updateBy, updateTime]
```

不在这里合并展开的理由：继承深度不定、多份同名父类可能分属不同模块，扫进 JSON 会把"哪些字段是本类声明的"这条信息永久抹掉，且体积翻倍。给链接比给答案更耐用。

实测：573 个实体有 `extends`，505 个（88%）的 `extends_refs` 至少解析出一项；解析不出的全是 JDK / 第三方类（`RuntimeException`、`SSLSocketFactory`），本就不在扫描范围内。

> 实测内部 Java 项目：7688 个实体、45290 个字段。字段名频次最高的是 `id`(1189)、`delFlag`(384)——业务主键、逻辑删除标记这类字段能在 JSON 里直接看到。

## 实体的两级结构（v2.0 核心）

实体分两级表达，职责不同：

- **节点级 `EntityRef`**：出现在 `Endpoint.entities` 和 `ChainNode.symbol.entities`。描述"这个签名里用到了什么实体"，天然属于所在节点，**不带来源字段**。
- **链路级 `EntitySummary`**：出现在 `Chain.entities`。描述"这条接口链路的数据面"，**一个实体名只出现一次**，用数组完整表达它在多处的使用。

### EntityRef（节点级实体引用）

| 字段 | 类型 | 说明 |
|---|---|---|
| `name` | str | 实体类型名，如 `UserVO` |
| `qualified_name` | str | **3.1 新增**：解析后的限定名，回指顶层 `entities[]`；解析不出时为空串 |
| `role` | str | `param` / `return` / `field` / `local` |
| `generic_args` | str[] | 泛型实参，如 `List<UserVO>` 中的 `UserVO` |

### EntitySummary（链路级实体聚合）

| 字段 | 类型 | 说明 |
|---|---|---|
| `name` | str | 实体类型名，链路内唯一 |
| `qualified_name` | str | **3.1 新增**：该链路内所有引用解析出的唯一限定名；有歧义或未解析时为 `""` |
| `roles` | str[] | 该实体在链路中扮演过的**全部角色**，去重并排序 |
| `generic_args` | str[] | 泛型实参并集，去重并排序 |
| `source_nodes` | int[] | 出现过的**所有节点下标**，去重并排序；空数组表示仅出现在接口声明处 |
| `at_endpoint` | bool | 是否也出现在接口声明处（如 `@PathVariable` 参数） |

示例：

```json
{
  "name": "BsPresStatisticalVo",
  "roles": ["return"],
  "generic_args": [],
  "source_nodes": [1, 2, 3],
  "at_endpoint": false
}
```

同一个实体可能在 Controller、Service、ServiceImpl 多层反复出现——v2.0 把它聚合成**一条**记录，而不是像 v1.1 那样拆成三条 `source_node` 不同的行。消费方统计接口数据面时直接取 `Chain.entities.length`，无需再自行去重。

### 反查用法

- "这个实体出现在哪些方法" → 取 `source_nodes`，逐个索引 `Chain.nodes[i]`。
- "这个方法的签名用了哪些实体" → 直接读 `Chain.nodes[i].symbol.entities`。
- "这个实体是不是接口入参" → 检查 `at_endpoint` 且 `roles` 含 `param`。

## Location

| 字段 | 类型 | 说明 |
|---|---|---|
| `file` | str | 相对项目根目录的路径 |
| `line` | int | 1-based 行号，0 表示未知 |
| `column` | int | 1-based 列号，0 表示未知 |

## 已知边界

- **Mapper 之后不追踪**：链路止于 Mapper 方法签名，不含 SQL 查询阶段（设计如此，非缺陷）。
- **框架方法断链**：继承框架父类的方法不在源码中，以 `kind=framework` 占位。
- **动态语言精度**：Go/Python/TypeScript 靠启发式绑定，可能漏报；Java 最深。
- **warnings 非结构化**：当前为自由文本，程序化判断请用 `kind` / `layer`。
- **测试代码默认不扫**（v3.4）：见"测试代码默认不扫"一节。被跳过的文件不进 `stats.ignored_dirs`（那里只记备份/拷贝目录），是和无接口声明等价的处理。
- **路由前缀只解析静态可判的形态**（v3.4）：Go 支持 `X.Group("...")` 链与注册函数传参，Python 支持 `APIRouter(prefix=)` / `include_router(prefix=)` / 全大写常量，TS 支持 `setGlobalPrefix`。以下写法仍会得到相对路径：前缀来自运行时拼接（`"/"+tenant+"/api"`）、环境变量、配置文件、或经过中间变量的二次赋值。这类路径不会报错，只是短一截——下游应把 `path` 当作"源码里能静态看到的最长确定前缀"，而不是绝对保证。若需要完整路径，只能人工回读注册链补齐；工具不会为了"补全"而猜。
- **匿名 handler 用位置命名**（v3.4）：gin 的 `router.GET("/ping", func(c *gin.Context){...})` 没有函数名，`handler_method` 记为 `anonymous:<行号>`。真实 Go 编译器会叫 `main.main.func1`，但那个名字依赖函数嵌套深度，跨版本不稳定。
- **Python 的 `Depends` 参数不登记**（v3.4）：`session: SessionDep`、`current_user: CurrentUser` 是依赖注入，不是请求输入字段。登记成 `unknown` 会让下游以为接口有个来源不明的入参。别名通过 `X = Annotated[..., Depends(...)]` / `X = Depends(...)` 识别。
- **Python 的类类型参数按 body 处理**（v3.4）：`item_in: ItemCreate` 没写 `Body()`，但 FastAPI 的规则是"非标量类型 = 请求体"。模型可能定义在别的文件、无法查证，仍判 `body`——这是框架的硬规则，不是猜测。`Request`/`Response`/`BackgroundTasks`/`UploadFile` 等框架对象整条跳过。
- **无参参数装饰器表示整体注入**（v3.4，TS）：`@Param() params`、`@Query() query` 注入的是整组参数对象，`param_details[].name` 是变量名而非字段名，字段在 DTO 里。看 `annotations` 能识别这种形态。
- **注解语义不解读，只收原文**（v3.5）：`annotations` / `class_annotations` / `annotation_args` / `class_annotation_args` 记录的是源码事实（注解简名与参数原文），工具不判断它意味着什么。`@Inner`、`@InnerAuth`、`@IgnoreAuth` 这类业务框架自定义注解可能表达"免鉴权/仅内部调用"，但不同框架同名注解含义未必一致，工具**不会**把它们写进 `auth`/`hidden`，也不提供 `internal` 之类的语义字段——这属于下游安全分析要做的判断。需要注解含义时回读注解定义（Javadoc 里的"服务调用不鉴权注解"这类说明）或业务框架文档。注解只记录**简名**，不含包名：区分同名注解要靠源码 `import`，按原则不从 import 推断。
- **语义字段已覆盖四种语言**（v3.3，原 v2.2 只有 Java）：`title`/`description`/`tags`/`deprecated`/`hidden`/`auth`/`Symbol.doc` 现在由四种适配器各自填充，依据见"各语言的推导依据"。**仍然是空的三种典型情况**：Go 没写注释、Python 没写 docstring 与装饰器参数、TS 没接 `@nestjs/swagger`。这些是"源码里就没有"，不是"工具没采"。
- **swaggo 的 `@Param` 优先于实现**（v3.4，Go）：`@Param name body string false` 与函数体里的 `c.PostForm("name")` 冲突时，`source` 取声明值（`body`），实现读法留在 `annotations`（`PostForm`）。真实项目里这种不一致并不少见（go-gin-example 的 `/tags/export` 就是声明写 `body`、实现读 `PostForm`），工具不裁决谁对，只把两边都留下。`@Param` 的 `type` 也直接取声明值，不与推断结果合并——`c.DefaultQuery` 拿到的是字符串，但声明写 `int` 时应看到 `int`。
- **swaggo 只解析五类注解**（v3.4，Go）：`@Summary`/`@Description`/`@Tags`/`@Deprecated`/`@Param`。`@Security` 不写进 `auth`（`auth` 的语义是"中间件/守卫"，scheme 名混进去会让下游误判）；`@Success`/`@Failure` 的响应模型不进 `entities`（那是响应体，与"请求输入面"是两回事）；`@Router` 不覆盖 `path`（路径由注册处 + 前缀解析得到，更可靠）。
- **`auth` 是启发式，不是授权结论**（v3.3，v3.4 补齐传播）：Go 靠中间件名、Python 靠依赖名、TS 靠 `@UseGuards` / `forRoutes`，都只说明"存在这层拦截"。中间件内部到底校验什么、有没有漏洞，静态扫描无法判断。下游不要把 `auth=[]` 直接等同于"无鉴权"——可能是用全局中间件或网关统一拦截的。
- **`auth` 的传播范围**（v3.4）：Go 沿 `Group`/`Use` 链回溯，**按行号只取注册点之前挂的中间件**（`v1.Use(AuthMiddleware)` 写在文件中间时，前面注册的接口是裸的）；Python 认 `Depends(get_current_user)` 与它的 `Annotated` 别名，普通依赖（`get_db`）不算；TypeScript 认 `@UseGuards` 与 module 里 `forRoutes({path, method})`，能精确到单个方法。三者都不解析中间件/守卫的内部实现。
- **文档注释只认紧邻上方**（v2.2）：注释与声明之间最多隔一个空行；连续多行 `//` 注释只取最后一行。这样做是为了避免把上一个成员的注释错挂到当前成员。
- **前端静态资源默认不扫**（v2.2 补丁）：`*.min.js` / `*.bundle.js` / `*.chunk.js` 等压缩打包产物，以及 `resources/static`、`webapp/resources` 这类 Java 项目内嵌前端目录，默认跳过。原因是被 TypeScript 适配器扫成伪接口——内部 Java 项目里 `g2.min.js` 单文件就贡献了 302 条。这些跳过**不记入** `stats.ignored_dirs`（它们本就不含接口声明，同 `target`/`node_modules` 处理）。若项目确实在上述目录放真实后端代码，用 `--no-default-ignore` 恢复全量扫描。
- **配置占位符不求值**（v3.0 补充）：`${oss.http.prefix:}/oss/bucket` 这类 Spring 占位符会原样留在 `path` 里，因为它的真实值在配置中心或启动参数中，静态扫描拿不到。这类路径**也不做前导斜杠规范化**（前缀可能自带协议与端口），因此 `path` 不以 `/` 开头是预期行为，消费方按前缀字符串处理即可。
- **同包同名嵌套类的限定名会撞车**（v3.1）：`net.x.vo.CoordsDTO` 若在同一文件的不同外部类里各定义一次，两处都会产出同一个 `qualified_name`，去重时只保留按源码位置靠前的那份（行为稳定、可复现，但字段可能不是引用处真正对应的那份）。引用处源码本应写 `TencentReportOcrVo.CoordsDTO`，当前类型提取只取末段。需要精确字段时按 `location` 回读源码。
- **import 不参与限定名解析**（v3.1）：跨包同名类靠"同包优先"消歧，不解析 `import` 语句。因此 `com.example.web` 下的类引用 `UserReq` 时，若两个包的 `UserReq` 都不同包，`qualified_name` 会是空串（宁可留空也不错）。
- **`param_details` 是体积大头**（v3.1）：它挂在每个方法节点上，会随链路节点重复出现。内部 Java 项目全量 39.4 MB，其中实体字段 6.1 MB、参数结构化约 10 MB。若下游只做接口清单核对，可用 `--no-entity-fields` 与 `--no-annotation-args` 压到 32.3 MB。
- **参数结构化与实体字段已覆盖四种语言**（v3.3）：Java 靠注解、Go 靠函数体读取动作、Python 靠参数默认值与模型基类、TypeScript 靠参数装饰器。判定不出时给 `unknown` / 空数组，**空数组在 v3.3 之后表示"确实没采到"，不再是"没实现"**。各语言的推导细节见"各语言的推导依据"。
- **Go 的 `net/http` 净 handler 拿不到入参**（v3.3）：`func UserHandler(w, r)` 里若用 `r.FormValue("x")` 能识别，但用 `json.NewDecoder(r.Body).Decode(&req)` 这类跨语句手工解码的写法无法还原字段，`param_details` 会是空数组。这类接口的输入面要回读源码。
- **TypeScript 的 Express 风格同样拿不到**（v3.3）：`router.post('/', (req, res) => ...)` 从 `req.body` 里手工取字段，静态扫描只见调用不见字段名，`param_details` 为空。NestJS 的装饰器写法可完整识别。
- **`http_method_effective` 可能失真**（v3.2）：`handler_name` 这一档是启发式，`delete` 类方法名一律推断为 `POST`（规范禁止 `DELETE` 接口时的常见写法），实际是否为 `POST` 要看源码。`annotation` 档依赖 `annotation_args`，被 `--no-annotation-args` 关闭后该档失效。**不要用它替代 `http_method`**——后者才是源码声明的事实。
- **`extends_refs` 只能定位项目内父类**（v3.2）：JDK 与第三方父类（`RuntimeException`、`SSLSocketFactory`）解析不出，`qualified_name` 为空串。这些类的字段静态扫描本来就拿不到。
- **索引与主文件必须同批使用**（v3.2）：`index.json` 的 `id` 是主文件的主键，两者由同一次扫描产出。不要拿旧 `index.json` 配新 `chainmap.json`，否则 id 对不上。

## 从 v1.1 迁移到 v2.0

v2.0 是**破坏性变更**，以下字段发生变化：

| v1.1 | v2.0 | 迁移方式 |
|---|---|---|
| `Chain.entities[]` 中每个实体一条引用，可能同名多条 | 每个实体名一条 `EntitySummary` | 按 `name` 分组，合并为一条 |
| `EntityRef.role`（单值） | `EntitySummary.roles[]`（数组） | 把同名的多条 `role` 收集成数组 |
| `EntityRef.source_node`（单值，可为 `null`） | `EntitySummary.source_nodes[]` + `at_endpoint` | 所有非 `null` 的 `source_node` 收集成数组；`null` 的改为 `at_endpoint=true` |
| `Endpoint.entities[]` / `Symbol.entities[]` 的 `source_node` | 字段删除 | 直接移除该字段的读取 |

迁移示例（伪代码）：

```python
# v1.1 读取
for e in chain["entities"]:
    print(e["name"], e["role"], e["source_node"])

# v2.0 读取
for e in chain["entities"]:
    print(e["name"], e["roles"], e["source_nodes"], e["at_endpoint"])
```

如果消费方只关心"接口涉及哪些实体名"，改动最小：把取 `e["name"]` 的代码保持不变即可（结果从可能重复变为保证唯一）。
