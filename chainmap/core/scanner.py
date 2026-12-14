"""源码文件发现：递归扫描项目目录，按扩展名分派给适配器。"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from .adapter import LanguageAdapter

DEFAULT_IGNORES = {
    ".git", ".svn", ".hg", ".idea", ".vscode", "node_modules", "target", "build",
    "out", "dist", "venv", ".venv", "__pycache__", ".pytest_cache", ".mypy_cache",
    "vendor", "third_party", "generated", "gen", "coverage", ".gradle", ".mvn",
}

# 备份/拷贝目录：真实项目里常见「xxx - 副本」「xxx_copy」「xxx.bak」，
# 里面的代码是整份复制，扫进来会造成接口重复与错误的源码定位。
# 刻意不匹配 old（xxl-job 等框架有合法的 core/old 包）。
COPY_DIR_PATTERN = re.compile(r"(副本|\bcopy\b|\bbackup\b|\bbak\b|_bak$)", re.IGNORECASE)

# 压缩/打包产物：人不会在里面写注释或接口定义，扫进来只会产生伪接口。
# 真实案例：g2.min.js（echarts 类图表库）单文件贡献 302 条假接口。
MINIFIED_FILE_PATTERN = re.compile(
    r"\.min\.(js|mjs|cjs|ts|css)$|[-.]bundle\.js$|\.chunk\.js$",
    re.IGNORECASE,
)

# Java 项目里塞的前端静态资源目录。这些目录下不会有后端接口声明，
# 但会被 TypeScript 适配器扫成接口（jQuery、编辑器库、页面脚本都可能中招）。
# 只匹配「resources/静态目录」「webapp/前端目录」这类强特征组合，
# 不用裸 static/lib —— Java 包名里 lib 很常见，误杀会漏掉真实代码。
ASSET_DIR_PATTERN = re.compile(
    r"(^|/)(resources/(static|public|templates|META-INF/resources)|webapp/(resources|static))(?:/|$)",
    re.IGNORECASE,
)

# 测试代码里的路由不是攻击面。真实案例：gin 的 realworld 示例把路由注册抄进了
# `articles/unit_test.go`，产出 `GET /test`、`POST /users` 这类根本不对外暴露的
# "接口"，还会和真实路由的 `/api/users` 混在一起，下游无法分辨哪个能打。
# 只按文件名判定，不用目录名 —— `test/` 目录里放生产代码的项目并不少见。
TEST_FILE_PATTERN = re.compile(
    r"(_test\.go|_test\.py|^test_.*\.py$|conftest\.py"
    r"|\.(spec|test|e2e-spec|e2e)\.(ts|tsx|js|jsx)$"
    r"|Tests?\.(java|kt|scala)$"
    r"|_spec\.rb$)",
    re.IGNORECASE,
)


@dataclass
class SourceFile:
    path: Path
    rel_path: str
    adapter: LanguageAdapter
    source: bytes
    package: str = ""


class Scanner:
    def __init__(
        self,
        root: str | Path,
        adapters: list[LanguageAdapter],
        ignores: set[str] | None = None,
        max_file_size: int = 2 * 1024 * 1024,
        use_default_ignores: bool = True,
        include_tests: bool = False,
    ) -> None:
        self.root = Path(root).resolve()
        self.adapters = adapters
        self.use_default_ignores = use_default_ignores
        self.include_tests = include_tests
        base = DEFAULT_IGNORES if use_default_ignores else set()
        self.ignores = base | (ignores or set())
        self.max_file_size = max_file_size
        self.ignored_dirs: list[str] = []
        self.ext_map: dict[str, LanguageAdapter] = {}
        for adapter in adapters:
            for ext in adapter.extensions:
                self.ext_map[ext.lower()] = adapter

    def _is_ignored_dir(self, name: str, rel: str) -> bool:
        """目录是否应跳过：显式名单、隐藏目录、备份拷贝目录、前端静态资源目录。

        只有备份/拷贝目录会记进 ignored_dirs —— target/.git 这类是预期内的，
        前端静态资源同理（它们本来就不含接口声明），记下来只会淹没统计；
        备份目录是审计时要明确告知用户"这里没扫"。
        """
        if name in self.ignores or name.startswith("."):
            return True
        if not self.use_default_ignores:
            return False
        if COPY_DIR_PATTERN.search(name):
            self.ignored_dirs.append(rel)
            return True
        return bool(ASSET_DIR_PATTERN.search(rel))

    def _is_ignored_file(self, filename: str) -> bool:
        """压缩/打包产物与测试代码不是生产接口的来源，跳过。"""
        if not self.use_default_ignores:
            return False
        if self.include_tests:
            return bool(MINIFIED_FILE_PATTERN.search(filename))
        return bool(
            MINIFIED_FILE_PATTERN.search(filename) or TEST_FILE_PATTERN.search(filename)
        )

    def scan(self) -> tuple[list[SourceFile], list[tuple[str, str]]]:
        found: list[SourceFile] = []
        failed: list[tuple[str, str]] = []
        self.ignored_dirs = []
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = [
                d for d in dirnames
                if not self._is_ignored_dir(
                    d, (Path(dirpath) / d).relative_to(self.root).as_posix()
                )
            ]
            for filename in filenames:
                if self._is_ignored_file(filename):
                    continue
                ext = Path(filename).suffix.lower()
                adapter = self.ext_map.get(ext)
                if adapter is None:
                    continue
                full = Path(dirpath) / filename
                try:
                    if full.stat().st_size > self.max_file_size:
                        continue
                    source = full.read_bytes()
                except OSError as exc:
                    failed.append((str(full), str(exc)))
                    continue
                rel = full.relative_to(self.root).as_posix()
                package = self._detect_package(rel, adapter)
                found.append(SourceFile(full, rel, adapter, source, package))
        found.sort(key=lambda f: f.rel_path)
        return found, failed

    @staticmethod
    def _detect_package(rel_path: str, adapter: LanguageAdapter) -> str:
        """从路径推断命名空间/包。Java 的包以实际 package 声明为准，由适配器覆盖。"""
        parts = rel_path.split("/")[:-1]
        if not parts:
            return ""
        if adapter.name == "java":
            # 尝试 src/main/java 之后的路径
            for marker in ("src/main/java/", "src/test/java/"):
                if rel_path.startswith(marker):
                    return ".".join(rel_path[len(marker):].split("/")[:-1])
        if adapter.name == "go":
            return "/".join(parts)
        return ".".join(parts)
