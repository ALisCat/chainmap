"""命令行入口：chainmap scan <path> [options]"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__
from .core.pipeline import scan_project
from .emitter.json_emitter import emit_json
from .emitter.index_emitter import chain_file_name, emit_chain_doc, emit_index
from .emitter.markdown_emitter import emit_markdown
from .emitter.mermaid_emitter import emit_mermaid

SUPPORTED = ("java", "go", "python", "typescript")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="chainmap",
        description="静态扫描项目源码，提取接口及其完整调用链路（不含数据查询阶段）",
    )
    parser.add_argument("--version", action="version", version=f"chainmap {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    scan = sub.add_parser("scan", help="扫描项目")
    scan.add_argument("path", help="项目根目录")
    scan.add_argument(
        "-l", "--languages", default="",
        help="启用的语言，逗号分隔（默认自动：加载全部已安装的 grammar）；"
             "显式指定时，该语言的 grammar 未安装会直接报错",
    )
    scan.add_argument(
        "-f", "--format", default="json,markdown,mermaid",
        help="输出格式，逗号分隔（默认全部）",
    )
    scan.add_argument("-o", "--output", default="./chainmap-out", help="输出目录")
    scan.add_argument("--max-depth", type=int, default=12, help="最大递归深度")
    scan.add_argument("--exclude", default="", help="额外忽略的目录名，逗号分隔")
    scan.add_argument(
        "--no-default-ignore", action="store_true",
        help="关闭默认忽略规则（不再跳过 target/.git、备份拷贝目录与测试文件）",
    )
    scan.add_argument(
        "--include-tests", action="store_true",
        help="把测试代码也纳入扫描（默认跳过 *_test.go / test_*.py / *.spec.ts 等）。"
             "测试里注册的路由不对外暴露，默认排除以免污染接口清单",
    )
    scan.add_argument(
        "--no-annotation-args", action="store_true",
        help="不输出注解原始键值（annotation_args 置空），可减小 JSON 体积；"
             "标题/说明/分组/权限等已提炼的语义字段不受影响",
    )
    scan.add_argument(
        "--no-entity-fields", action="store_true",
        help="不输出实体字段（entities[].fields 置空，条目与限定名保留），"
             "可减小 JSON 体积；参数结构化信息不受影响",
    )
    scan.add_argument(
        "--no-index", action="store_true",
        help="不产出 index.json（默认产出：接口摘要索引，体积约为主文件的 3%%~6%%，"
             "供读不完完整 JSON 的消费方先做筛选）",
    )
    scan.add_argument(
        "--split-by-endpoint", action="store_true",
        help="额外把每条链路拆成 chains/<id>.json，便于按接口单独读取",
    )
    scan.add_argument("--quiet", action="store_true", help="不打印摘要到 stdout")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command != "scan":
        return 1

    langs = [x.strip().lower() for x in args.languages.split(",") if x.strip()]
    invalid = [x for x in langs if x not in SUPPORTED]
    if invalid:
        print(f"不支持的语言：{', '.join(invalid)}（支持：{', '.join(SUPPORTED)}）", file=sys.stderr)
        return 2

    excludes = {x.strip() for x in args.exclude.split(",") if x.strip()} or None
    result = scan_project(
        args.path, languages=langs or None, excludes=excludes, max_depth=args.max_depth,
        ignore_defaults=not args.no_default_ignore,
        include_tests=args.include_tests,
        emit_annotation_args=not args.no_annotation_args,
        emit_entity_fields=not args.no_entity_fields,
    )

    out_dir = Path(args.output).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    formats = {x.strip().lower() for x in args.format.split(",") if x.strip()}
    written: list[str] = []

    if "json" in formats:
        p = out_dir / "chainmap.json"
        p.write_text(emit_json(result), encoding="utf-8")
        written.append(str(p))
        if not args.no_index:
            ip = out_dir / "index.json"
            ip.write_text(emit_index(result), encoding="utf-8")
            written.append(f"{ip}  （{len(result.chains)} 条接口摘要）")
        if args.split_by_endpoint:
            chain_dir = out_dir / "chains"
            chain_dir.mkdir(parents=True, exist_ok=True)
            for chain in result.chains:
                (chain_dir / chain_file_name(chain)).write_text(
                    emit_chain_doc(chain), encoding="utf-8"
                )
            written.append(f"{chain_dir}  （{len(result.chains)} 个链路文件）")
    if "markdown" in formats:
        p = out_dir / "chainmap.md"
        p.write_text(emit_markdown(result), encoding="utf-8")
        written.append(str(p))
    if "mermaid" in formats:
        p = out_dir / "chainmap.mmd"
        p.write_text(emit_mermaid(result), encoding="utf-8")
        written.append(str(p))

    if not args.quiet:
        s = result.stats
        print(f"扫描完成：{s.files_scanned} 文件，{s.endpoints_found} 接口，{s.chains_built} 链路")
        if s.unavailable_languages:
            print(
                f"  未启用的语言（grammar 未安装）：{', '.join(s.unavailable_languages)}"
            )
        if s.endpoints_merged:
            print(f"  合并重复接口 {s.endpoints_merged} 条（同路由同处理器的多份实现）")
        if s.ignored_dirs:
            print(f"  跳过备份/拷贝目录 {len(s.ignored_dirs)} 个：")
            for d in s.ignored_dirs[:5]:
                print(f"    - {d}")
        for p in written:
            print(f"  -> {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
