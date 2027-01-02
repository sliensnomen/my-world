"""Build a local My World candidate on the native target. Never publish."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import time

from prepare_runtime import DESKTOP, python_exe, target_triple


def run(*args, **kwargs):
    subprocess.run(args, cwd=DESKTOP, check=True, **kwargs)


def verify(runtime, exe):
    app = runtime / "app"
    for rel in ("web/author/index.html", "web/author/api.js", "web/author/session.js",
                "web/author/shell.css", "web/author/app.js", "web/author/panels.js",
                "web/author/orbit.svg", "web/index.html", "web/mindmap.html",
                "unified/author.py", "unified/write.py", "serve.py", "store/parse.py"):
        if (app / rel).read_bytes() != (DESKTOP.parent / rel).read_bytes():
            raise SystemExit(f"运行时文件不一致 {rel}")
    env = dict(os.environ, CANONLINT_DESKTOP_RUNTIME=str(runtime),
               PYTHONPATH=str(runtime / "site-packages"), PYTHONUTF8="1",
               PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1")
    with tempfile.TemporaryDirectory() as tmp:
        world = Path(tmp) / "My World 试写"
        run(python_exe(runtime), app / "canonlint.py", "init", "--unified",
            "--name", "雾海纪事", world, env=env)
        for kind, file in (("character", "deng.md"), ("character", "tides.md")):
            folder = world / "entries" / kind
            folder.mkdir(exist_ok=True)
            shutil.copyfile(DESKTOP / "example" / file, folder / file)
        subprocess.run([python_exe(runtime), "-c",
                        "import sys; from unified.author import build_author_audit; "
                        "r=build_author_audit(sys.argv[1]); print(r['counts']); "
                        "sys.exit(int(len(r['claim_conflicts'])!=1 or bool(r['claim_issues']) "
                        "or bool(r['counts']['rule_errors'])))", world],
                       cwd=app, env=env, check=True)
        run(exe, "--self-test-world", world, env=env, timeout=90)
    print("已验证运行时、独立示例与作者入口", target_triple())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--verify-only", type=Path, metavar="RUNTIME")
    parser.add_argument("--pbs-tag")
    parser.add_argument("--sha256")
    args = parser.parse_args()
    windows = platform.system() == "Windows"
    binary = "canonlint-desktop" + (".exe" if windows else "")
    target = DESKTOP / "target"
    if args.verify_only:
        verify(args.verify_only.resolve(), target / "debug" / binary)
        return
    if target_triple() not in ("x86_64-pc-windows-msvc", "aarch64-apple-darwin",
                               "x86_64-apple-darwin"):
        parser.error("请在 Windows x64 或 macOS 原生构建")
    if not args.pbs_tag or not args.sha256:
        parser.error("请固定便携 Python 的 --pbs-tag 与对应资产 --sha256")
    run(sys.executable, "scripts/prepare_runtime.py", "--pbs-tag", args.pbs_tag,
        "--sha256", args.sha256)
    run("cargo", "test", "--locked")
    run("cargo", "build", "--locked")
    verify(DESKTOP / "runtime", target / "debug" / binary)
    bundle = "nsis" if windows else "dmg"
    started = time.time() - 2
    run("npx.cmd" if windows else "npx", "--yes", "@tauri-apps/cli@2.13.1",
        "build", "--bundles", bundle)
    dest = target / "release" / "bundle" / bundle
    files = [p for p in dest.glob("*.exe" if windows else "*.dmg") if p.stat().st_mtime >= started]
    if not files:
        raise SystemExit("没有本次生成的安装包")
    config = json.loads((DESKTOP / "tauri.conf.json").read_text(encoding="utf8"))
    for file in files:
        with file.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        print(config["productName"], config["version"], target_triple(), file, digest)
        file.with_suffix(file.suffix + ".sha256").write_text(f"{digest}  {file.name}\n", encoding="utf8")


if __name__ == "__main__":
    main()
