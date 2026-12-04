"""干净机器第一步：建 `.venv` 并装依赖（第十一步 / 16.6 判据 8）。

为什么不用一行 `python -m venv + pip install`：
- 有的机器用 `uv` 管虚拟环境，`uv venv` 建出来的 venv 里没有 pip，
  直接 `python -m pip` 会报 "No module named pip"；
- 有的机器是标准 `venv`，里面只有 pip。

所以这里先看有没有 uv，有就用 uv，没有才回退 pip，两种都试过再报错。

用法：
    python scripts/bootstrap.py                 # 默认装到 ./.venv
    python scripts/bootstrap.py --venv D:/x/venv
    python scripts/bootstrap.py --extras ""      # 只装运行时依赖，不装 dev
"""

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class BootstrapError(RuntimeError):
    """安装失败：消息里写下一步。"""


def _venv_python(venv: Path) -> Path:
    return venv / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")


def _run(cmd: list[str], hint: str | None = None) -> None:
    print(f"    $ {' '.join(cmd)}", flush=True)
    code = subprocess.run(cmd, cwd=ROOT, check=False).returncode
    if code != 0:
        raise BootstrapError(
            f"命令失败（exit {code}）：{' '.join(cmd)}" + (f"\n{hint}" if hint else "")
        )


def _ensure_venv(venv: Path) -> Path:
    python = _venv_python(venv)
    if python.exists():
        print(f"[1/2] 复用已有虚拟环境 {venv}")
        return python

    print(f"[1/2] 建虚拟环境 {venv}")
    if shutil.which("uv"):
        _run(["uv", "venv", str(venv)])
    else:
        _run(
            [sys.executable, "-m", "venv", str(venv)],
            hint="缺少 venv 模块时先装 python3-venv（Debian/Ubuntu）",
        )
    if not python.exists():
        raise BootstrapError(f"虚拟环境建好了但找不到解释器：{python}")
    return python


def _install(python: Path, extras: str) -> None:
    target = f".[{extras}]" if extras else "."
    print(f"[2/2] 安装 {target}")
    if shutil.which("uv"):
        print("    用 uv（venv 里没有 pip 也能装）")
        _run(["uv", "pip", "install", "--python", str(python), "-e", target])
        return
    print("    用 pip")
    _run(
        [str(python), "-m", "pip", "install", "-U", "pip"],
        hint="没有 pip 的 venv（uv 建的）请先装 uv：https://docs.astral.sh/uv/",
    )
    _run([str(python), "-m", "pip", "install", "-e", target])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="建 .venv 并安装 GDC 依赖")
    parser.add_argument("--venv", default=".venv", help="虚拟环境目录（默认 .venv）")
    parser.add_argument("--extras", default="dev", help="可选的 extras（默认 dev）")
    args = parser.parse_args(argv)

    venv = Path(args.venv)
    if not venv.is_absolute():
        venv = ROOT / venv

    print("==> 准备运行环境")
    try:
        python = _ensure_venv(venv)
        _install(python, args.extras)
    except BootstrapError as error:
        print(f"\n安装失败：{error}", file=sys.stderr)
        return 1

    print()
    print("==> 就绪")
    print(f"    解释器  {python}")
    print("    下一步  make demo（或 python scripts/demo.py）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
