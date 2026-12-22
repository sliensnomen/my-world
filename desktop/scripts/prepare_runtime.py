#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""为 Tauri 壳生成可搬运的 runtime/（便携 Python + canonlint 源码 + pyyaml）。

用法（在仓库根或 desktop/ 下都行）：

    python3 desktop/scripts/prepare_runtime.py            # 自动识别平台，下载 python-build-standalone
    python3 desktop/scripts/prepare_runtime.py --staging-only
    python3 desktop/scripts/prepare_runtime.py --from-local-python /usr/bin/python3

产物目录（默认 desktop/runtime）：

    runtime/python/…            便携 CPython 3.12（python-build-standalone install_only）
    runtime/site-packages/…     pyyaml（PYTHONPATH 注入）
    runtime/app/serve.py        canonlint 应用（serve.py / canonlint.py / … / web/）

壳启动时：python runtime/app/serve.py <世界> --host 127.0.0.1 --port … --writable --quiet
"""
from __future__ import annotations

import argparse
import json
import os
import hashlib
import platform
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
DESKTOP = HERE.parent
REPO = DESKTOP.parent

TARGET_TRIPLES = {
    ("Linux", "x86_64"): "x86_64-unknown-linux-gnu",
    ("Linux", "aarch64"): "aarch64-unknown-linux-gnu",
    ("Darwin", "x86_64"): "x86_64-apple-darwin",
    ("Darwin", "arm64"): "aarch64-apple-darwin",
    ("Windows", "AMD64"): "x86_64-pc-windows-msvc",
    ("Windows", "ARM64"): "aarch64-pc-windows-msvc",
}

APP_FILES = [
    "canonlint.py",
    "serve.py",
    "gitweb.py",
    "econ.py",
    "ledger.py",
    "wgp-client.js",
    "world.schema.json",
]
APP_DIRS = ["store", "unified", "judges", "classlint", "web"]


def target_triple() -> str:
    key = (platform.system(), platform.machine())
    if key not in TARGET_TRIPLES:
        raise SystemExit(f"暂不支持的平台：{key}；可手动传 --asset-url")
    return TARGET_TRIPLES[key]


def latest_pbs_asset(triple: str, py_series: str = "3.12", tag: str = "") -> tuple[str, str]:
    """tag 为空时取 latest（不做版本固定）；给定 tag 时只认那个发行。"""
    api = ("https://api.github.com/repos/astral-sh/python-build-standalone/releases/tags/" + tag
           if tag else
           "https://api.github.com/repos/astral-sh/python-build-standalone/releases/latest")
    req = urllib.request.Request(
        api,
        headers={"User-Agent": "canonlint-desktop-prepare-runtime"},
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = json.load(resp)
    tag = data.get("tag_name", "")
    matches = []
    for asset in data.get("assets", []):
        name = asset["name"]
        if not name.startswith(f"cpython-{py_series}."):
            continue
        if f"-{triple}-install_only_stripped.tar.gz" in name or f"-{triple}-install_only.tar.gz" in name:
            # 优先 stripped：体积小一半以上，运行完整
            priority = 0 if name.endswith("-install_only_stripped.tar.gz") else 1
            matches.append((priority, name, asset["browser_download_url"]))
    if not matches:
        raise SystemExit(f"python-build-standalone 最新发行 {tag} 里没有 {triple} 的 {py_series} 资产")
    matches.sort(key=lambda item: (item[0], item[1]))
    _, name, url = matches[0]
    return name, url


def download(url: str, dest: Path, sha256: str = "") -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    print(f"下载 {url}")
    req = urllib.request.Request(url, headers={"User-Agent": "canonlint-desktop-prepare-runtime"})
    digest = hashlib.sha256()
    with urllib.request.urlopen(req, timeout=600) as resp, open(dest, "wb") as out:
        while True:
            chunk = resp.read(1 << 20)
            if not chunk:
                break
            digest.update(chunk)
            out.write(chunk)
    got = digest.hexdigest()
    if sha256:
        if got.lower() != sha256.strip().lower():
            dest.unlink(missing_ok=True)
            raise SystemExit(f"SHA256 不符：期望 {sha256}，实际 {got}；已删除下载文件")
        print(f"SHA256 校验通过：{got}")
    else:
        print(f"注意：未提供 --sha256，本次不做完整性校验（实际 {got}）")


def extract_python(archive: Path, runtime: Path) -> Path:
    py_dir = runtime / "python"
    if py_dir.exists():
        shutil.rmtree(py_dir)
    tmp = Path(tempfile.mkdtemp(prefix="canonlint-pbs-", dir=str(runtime)))
    try:
        if archive.name.endswith(".zip"):
            with zipfile.ZipFile(archive) as zf:
                zf.extractall(tmp)
        else:
            with tarfile.open(archive) as tf:
                _safe_extract(tf, tmp)
        roots = [p for p in tmp.iterdir() if p.is_dir()]
        src = None
        for cand in roots:
            if (cand / "bin" / "python3").exists() or (cand / "python.exe").exists() or (cand / "bin" / "python").exists():
                src = cand
                break
        if src is None:
            # 有的包顶层就是 python/
            src = tmp / "python" if (tmp / "python").is_dir() else (roots[0] if roots else tmp)
        shutil.move(str(src), str(py_dir))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    exe = python_exe(runtime)
    if not exe.exists():
        raise SystemExit(f"解压后找不到 Python 可执行文件：{exe}")
    return exe


def _safe_extract(tf: "tarfile.TarFile", dest: Path) -> None:
    """优先用 3.12+ 的 data 过滤器；旧版退回逐条检查越界路径与链接条目。"""
    if hasattr(tarfile, "data_filter"):
        tf.extractall(dest, filter="data")
        return
    root = dest.resolve()
    for member in tf.getmembers():
        target = (root / member.name).resolve()
        if not str(target).startswith(str(root)):
            raise SystemExit(f"压缩包里有越界路径：{member.name}")
        if member.issym() or member.islnk():
            raise SystemExit(f"压缩包里有链接条目：{member.name}")
    tf.extractall(dest)


def python_exe(runtime: Path) -> Path:
    if platform.system() == "Windows":
        direct = runtime / "python" / "python.exe"
        return direct if direct.exists() else runtime / "python" / "Scripts" / "python.exe"
    return runtime / "python" / "bin" / "python3"


def copy_app(runtime: Path) -> None:
    app = runtime / "app"
    if app.exists():
        shutil.rmtree(app)
    app.mkdir(parents=True)
    for name in APP_FILES:
        src = REPO / name
        if src.is_file():
            shutil.copy2(src, app / name)
    for dname in APP_DIRS:
        src_dir = REPO / dname
        if not src_dir.is_dir():
            continue
        for src in src_dir.rglob("*"):
            if not src.is_file():
                continue
            rel = src.relative_to(REPO)
            parts = rel.parts
            if "__pycache__" in parts or dname == "classlint" and "tests" in parts:
                continue
            if dname != "web" and src.suffix not in (".py", ".json", ".yaml", ".txt"):
                continue
            dst = app / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
    # 字体 OFL 许可文本随包带（web/fonts 已是真实子目录，会被 rglob 收上；这里补根 LICENSE 便于核对）
    for lic in ("LICENSE", "LICENSE-PROTOCOL.md"):
        if (REPO / lic).is_file():
            shutil.copy2(REPO / lic, app / lic)


def prune_runtime(runtime: Path) -> None:
    """去掉桌面壳用不到的开发件（pip/tk/idle/头文件/测试），压体积。"""
    py = runtime / "python"
    targets = [py / "include", py / "share"]
    lib = py / "lib"
    if lib.is_dir():
        # 按实际版本目录推导，升级 Python 系列时不会漏裁
        for lp in lib.glob("python3.*"):
            targets += [lp / name for name in (
                "site-packages", "ensurepip", "idlelib", "tkinter",
                "turtledemo", "test", "pydoc_data", "turtle.py")]
        for p in lib.iterdir():
            n = p.name.lower()
            if any(k in n for k in ("tcl", "tk", "itcl", "pkgconfig")):
                targets.append(p)
    bins = py / "bin"
    if bins.is_dir():
        for p in bins.iterdir():
            n = p.name
            if n.startswith(("idle", "pip", "pydoc", "2to3")) or n.endswith("-config"):
                targets.append(p)
    for t in targets:
        if t.is_dir() and not t.is_symlink():
            shutil.rmtree(t, ignore_errors=True)
        elif t.exists() or t.is_symlink():
            try:
                t.unlink()
            except OSError:
                pass


def install_pyyaml(runtime: Path, py_exe: Path, fallback_python: str | None = None) -> None:
    target = runtime / "site-packages"
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)
    attempts = []
    if py_exe.exists():
        attempts.append([str(py_exe), "-m", "pip", "install", "--disable-pip-version-check",
                         "--no-warn-script-location", "--target", str(target), "pyyaml"])
    if fallback_python:
        attempts.append([fallback_python, "-m", "pip", "install", "--disable-pip-version-check",
                         "--no-warn-script-location", "--target", str(target), "pyyaml"])
    attempts.append([sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
                     "--no-warn-script-location", "--target", str(target), "pyyaml"])
    last = None
    for cmd in attempts:
        print("安装 pyyaml：", " ".join(cmd[:4]), "…")
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode == 0 and (target / "yaml").is_dir():
            return
        last = res.stderr or res.stdout
    raise SystemExit(f"pyyaml 安装失败：{last}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="生成 desktop/runtime（便携 Python + 应用源码 + pyyaml）")
    ap.add_argument("--runtime-dir", type=Path, default=DESKTOP / "runtime")
    ap.add_argument("--asset-url", default="")
    ap.add_argument("--from-local-python", default="",
                    help="开发兜底：不下载便携 Python，复用本机 Python（生成结构相同的 runtime，仅本机可用）")
    ap.add_argument("--cache-dir", type=Path, default=DESKTOP / ".cache")
    ap.add_argument("--pbs-tag", default=os.environ.get("CANONLINT_PBS_TAG", ""),
                    help="固定 python-build-standalone 的发行 tag（默认取 latest）")
    ap.add_argument("--sha256", default="",
                    help="下载资产的期望 SHA256；不给就不做完整性校验（会打印实际值）")
    ap.add_argument("--skip-python", action="store_true", help="只更新 app/ 与 site-packages")
    args = ap.parse_args(argv)

    runtime = args.runtime_dir.resolve()
    runtime.mkdir(parents=True, exist_ok=True)
    print(f"runtime 目录：{runtime}")

    copy_app(runtime)
    print(f"已复制应用源码：{runtime / 'app'}")

    py_exe = python_exe(runtime)
    if not args.skip_python:
        if args.from_local_python:
            # 仅本机开发用：放一个指向本机 Python 的包装脚本
            py_exe.parent.mkdir(parents=True, exist_ok=True)
            if platform.system() == "Windows":
                if any(ch in args.from_local_python for ch in '"%&^<>'):
                    raise SystemExit("本机 Python 路径含批处理特殊字符，包装脚本不安全；请换一个路径")
                py_exe = runtime / "python" / "python.exe"
                py_exe.write_text(f'@echo off\r\n"{args.from_local_python}" %*\r\n', encoding="utf-8")
            else:
                py_exe.write_text(
                    "#!/bin/sh\nexec " + shlex.quote(args.from_local_python) + ' "$@"\n',
                    encoding="utf-8")
                py_exe.chmod(0o755)
            print(f"使用本机 Python 包装：{py_exe} -> {args.from_local_python}")
        else:
            triple = target_triple()
            if args.asset_url:
                name, url = args.asset_url.rsplit("/", 1)[-1], args.asset_url
            else:
                name, url = latest_pbs_asset(triple, tag=args.pbs_tag)
            archive = args.cache_dir / name
            if not archive.is_file():
                download(url, archive, args.sha256)
            else:
                print(f"复用缓存：{archive}")
                if args.sha256:
                    got = hashlib.sha256(archive.read_bytes()).hexdigest()
                    if got.lower() != args.sha256.strip().lower():
                        raise SystemExit(f"缓存文件 SHA256 不符：期望 {args.sha256}，实际 {got}")
            py_exe = extract_python(archive, runtime)
            print(f"便携 Python 已就绪：{py_exe}")

    install_pyyaml(runtime, py_exe, args.from_local_python or None)
    print(f"pyyaml 已装到：{runtime / 'site-packages'}")
    if not args.from_local_python and (runtime / "python").is_dir():
        prune_runtime(runtime)
        print("已裁剪 pip/tk/idle/头文件等开发件")

    size = sum(p.stat().st_size for p in runtime.rglob("*") if p.is_file())
    print(f"完成。runtime 总大小约 {size / (1024 * 1024):.1f} MB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
