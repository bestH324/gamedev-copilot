"""一条命令拉起本地 Demo（第 16.2 章第十一步；对应 16.6 判据 1）。

做的事（每一步都可单独重跑）：
    1. 检查环境：Python 依赖、docker、git、.env
    2. 起 PostgreSQL 16（docker compose up -d postgres）
    3. 建表（alembic upgrade head）
    4. 种子：demo 项目 + data/demo-repo 目标仓库 + 代码索引
    5. 2 个历史任务：走真实链路 N1/N2/N6 → R1/R2/R6 + G2 → G1/G3/G4/G6
    6. 起 API，等 /health 变绿，打开工作台

用法：
    python scripts/demo.py                  # 全流程，前台跑服务
    python scripts/demo.py --no-serve       # 只准备数据，不起服务（CI 用）
    python scripts/demo.py --port 8081      # 换端口
    python scripts/demo.py --skip-docker    # 自己提供 PG16，不碰 docker
    python scripts/demo.py --no-open        # 不自动开浏览器

没装 make 也能用；装了 make 的话 `make demo` 等价于本脚本。
"""

import argparse
import importlib.util
import os
import shutil
import socket
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT / ".env"
ENV_TEMPLATE = ROOT / ".env.example"
VENV_PY = ROOT / (".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python")
SEED = ROOT / "scripts" / "seed.py"
SEED_HISTORY = ROOT / "scripts" / "seed_history.py"
UVICORN_LOOP = "shared.eventloop:selector_loop_factory"
DEPENDENCIES = ("uvicorn", "sqlalchemy", "alembic", "psycopg", "httpx")
PG_WAIT_S = 90
HEALTH_TIMEOUT_S = 90
TOTAL_STEPS = 6
# 子进程统一 UTF-8 输出：Windows 控制台默认 GBK，重定向到管道时会乱码
CHILD_PY = (sys.executable, "-X", "utf8")


class DemoError(RuntimeError):
    """启动失败：消息里直接写下一步该做什么。"""


def _configure_stdio() -> None:
    """本脚本要先于项目依赖跑起来，所以不 import shared.console。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            continue


def _step(index: int, text: str) -> None:
    print(f"[{index}/{TOTAL_STEPS}] {text}", flush=True)


def _ok(text: str) -> None:
    print(f"        ✓ {text}", flush=True)


def _warn(text: str) -> None:
    print(f"        ! {text}", flush=True)


def _capture(cmd: list[str], hint: str | None = None) -> tuple[int, str]:
    try:
        result = subprocess.run(
            cmd,
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
            check=False,
        )
    except FileNotFoundError as exc:
        raise DemoError(
            f"未找到命令 `{cmd[0]}`" + (f"\n        {hint}" if hint else "")
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise DemoError(f"命令超时：{' '.join(cmd)}") from exc
    return result.returncode, f"{result.stdout}{result.stderr}".strip()


def _run(cmd: list[str], *, hint: str | None = None) -> None:
    try:
        code = subprocess.run(cmd, cwd=ROOT, check=False).returncode
    except FileNotFoundError as exc:
        raise DemoError(
            f"未找到命令 `{cmd[0]}`" + (f"\n        {hint}" if hint else "")
        ) from exc
    if code != 0:
        message = f"命令失败（exit {code}）：{' '.join(cmd)}"
        raise DemoError(message + (f"\n        {hint}" if hint else ""))


def _reenter_venv(argv: list[str]) -> None:
    """make demo / python scripts/demo.py 都可能用系统 Python 启动。

    项目装了 .venv 时自动切过去，避免"依赖装在 venv、命令用系统 Python"的错配。
    """
    if not VENV_PY.exists():
        return
    try:
        same = Path(sys.executable).resolve() == VENV_PY.resolve()
    except OSError:
        same = False
    if same:
        return
    print(f"==> 用项目虚拟环境运行：{VENV_PY.relative_to(ROOT).as_posix()}")
    code = subprocess.run(
        [str(VENV_PY), str(Path(__file__).resolve()), *argv], cwd=ROOT, check=False
    ).returncode
    raise SystemExit(code)


def _missing_deps() -> list[str]:
    return [name for name in DEPENDENCIES if importlib.util.find_spec(name) is None]


def _ensure_env_file() -> None:
    if ENV_FILE.exists():
        return
    if not ENV_TEMPLATE.exists():
        raise DemoError("缺少 .env 与 .env.example，无法生成配置")
    shutil.copyfile(ENV_TEMPLATE, ENV_FILE)
    _ok(f"由 .env.example 生成 {ENV_FILE.name}")


def _ensure_docker() -> None:
    code, output = _capture(
        ["docker", "compose", "version"],
        hint="装 Docker Desktop 并启动后重试；自备 PG16 时加 --skip-docker",
    )
    if code != 0:
        raise DemoError(
            "`docker compose` 不可用：Docker Desktop 没启动？\n"
            f"        {output.splitlines()[0] if output else ''}\n"
            "        自备 PG16 时可加 --skip-docker"
        )


def _pg_endpoint() -> tuple[str, int]:
    from sqlalchemy.engine import make_url

    from shared.settings import get_settings

    url = make_url(get_settings().pg_dsn)
    return url.host or "127.0.0.1", url.port or 5432


def _wait_pg(host: str, port: int) -> None:
    deadline = time.monotonic() + PG_WAIT_S
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=2):
                return
        except OSError:
            time.sleep(1)
    raise DemoError(
        f"等不到 PostgreSQL {host}:{port}（{PG_WAIT_S}s）\n"
        "        看日志：docker compose logs postgres"
    )


def _port_busy(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((host, port))
        except OSError:
            return True
    return False


def _health_ok(url: str) -> bool:
    try:
        import httpx

        with httpx.Client(timeout=2) as client:
            return client.get(url).status_code == 200
    except Exception:  # noqa: BLE001 - 探活失败一律按"没起来"处理
        return False


def _wait_health(url: str, proc: subprocess.Popen[bytes]) -> None:
    deadline = time.monotonic() + HEALTH_TIMEOUT_S
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise DemoError(
                f"API 进程已退出（exit {proc.returncode}），看上面的报错；"
                "端口被占用也会这样，试试 --port 8081"
            )
        if _health_ok(url):
            return
        time.sleep(0.5)
    raise DemoError(f"健康检查超时（{HEALTH_TIMEOUT_S}s）：GET {url} 没返回 200")


def _open(url: str) -> None:
    try:
        webbrowser.open(url)
        _ok(f"已在浏览器打开 {url}")
    except Exception:  # noqa: BLE001 - 打不开就让用户手点
        _warn(f"没能自动打开浏览器，手动访问 {url}")


def _banner(host: str, port: int) -> None:
    base = f"http://{host}:{port}"
    print()
    print("==> Demo 已就绪")
    print(f"    工作台    {base}/ui/")
    print(f"    接口文档  {base}/docs")
    print(f"    健康检查  {base}/health")
    print("    演示脚本  16.4 的 7 步（README「一键演示」）")
    print("    停止      Ctrl+C（只停服务；数据库用 make down）")


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    parser = argparse.ArgumentParser(
        description="一条命令拉起 GDC 本地 Demo",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--host", default=None, help="监听地址（默认取 GDC_API_HOST）")
    parser.add_argument("--port", type=int, default=None, help="监听端口（默认 8080）")
    parser.add_argument("--no-serve", action="store_true", help="只准备环境与数据，不起服务")
    parser.add_argument("--no-open", action="store_true", help="不自动打开浏览器")
    parser.add_argument("--skip-docker", action="store_true", help="不启动 docker 里的 PG16")
    parser.add_argument("--skip-seed", action="store_true", help="跳过项目/仓库/历史任务种子")
    args = parser.parse_args(argv)

    _reenter_venv(sys.argv[1:] if argv is None else list(argv))

    missing = _missing_deps()
    if missing:
        raise SystemExit(
            "缺少依赖："
            + "、".join(missing)
            + "\n先跑 `make install`（或 python -m pip install -e \".[dev]\"）"
        )

    from shared.settings import get_settings

    settings = get_settings()
    host = args.host or settings.api_host
    port = args.port or settings.api_port
    base = f"http://{host}:{port}"
    started = time.monotonic()

    print("==> GDC 一键演示（make demo / python scripts/demo.py）")

    _step(1, "检查环境")
    _ensure_env_file()
    if not args.skip_docker:
        _ensure_docker()
        _ok("docker compose 可用")
    if shutil.which("git") is None:
        raise DemoError("没找到 git：提交与 PR 步骤需要它")
    _ok(f"python {sys.version.split()[0]}（{Path(sys.executable).name}）")

    if not args.skip_docker:
        _step(2, "起 PostgreSQL 16")
        _run(["docker", "compose", "up", "-d", "postgres"], hint="docker compose up 失败")
        pg_host, pg_port = _pg_endpoint()
        _wait_pg(pg_host, pg_port)
        _ok(f"PostgreSQL {pg_host}:{pg_port} 可连接")
    else:
        _step(2, "PostgreSQL 16（--skip-docker，用自备实例）")
        pg_host, pg_port = _pg_endpoint()
        _wait_pg(pg_host, pg_port)
        _ok(f"PostgreSQL {pg_host}:{pg_port} 可连接")

    _step(3, "建表（alembic upgrade head）")
    _run(
        [*CHILD_PY, "-m", "alembic", "upgrade", "head"],
        hint="迁移失败：检查 GDC_PG_DSN 与数据库权限",
    )
    _ok("表结构与最新迁移一致")

    if args.skip_seed:
        _step(4, "种子（--skip-seed 跳过）")
        _step(5, "历史任务（--skip-seed 跳过）")
    else:
        _step(4, "种子：demo 项目 + 目标仓库 + 代码索引")
        _run([*CHILD_PY, str(SEED)], hint="python scripts/seed.py 单独跑一次看详细报错")
        _ok("项目 / data/demo-repo / 代码索引就绪")

        _step(5, "历史任务：2 条，跑真实链路")
        _run(
            [*CHILD_PY, str(SEED_HISTORY)],
            hint="python scripts/seed_history.py 单独跑一次看详细报错",
        )
        _ok("历史任务可点开看节点时间线、评审、提交与 PR")

    if args.no_serve:
        print()
        print(f"==> 数据就绪，用时 {time.monotonic() - started:.1f}s（--no-serve 不起服务）")
        print("    python scripts/demo.py    # 起服务并打开页面")
        return 0

    _step(6, "起 API 并打开工作台")
    if _port_busy(host, port):
        if _health_ok(f"{base}/health"):
            _warn(f"{base} 已有服务在跑，直接复用它")
            if not args.no_open:
                _open(f"{base}/ui/")
            return 0
        raise DemoError(
            f"端口 {port} 被别的程序占用\n"
            f"        换端口：python scripts/demo.py --port {port + 1}"
        )

    cmd = [
        *CHILD_PY,
        "-m",
        "uvicorn",
        "api.main:app",
        "--host",
        host,
        "--port",
        str(port),
        "--loop",
        UVICORN_LOOP,
    ]
    proc = subprocess.Popen(cmd, cwd=ROOT)  # noqa: S603 - 固定命令，无外部输入
    try:
        _wait_health(f"{base}/health", proc)
        _ok(f"API 正常：{base}/health")
        if not args.no_open:
            _open(f"{base}/ui/")
        _banner(host, port)
        print(f"    准备用时  {time.monotonic() - started:.1f}s")
        print()
        return proc.wait()
    except KeyboardInterrupt:
        print("\n==> 收到 Ctrl+C，正在停服务…")
        return 0
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:  # pragma: no cover - 兜底
                proc.kill()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except DemoError as error:
        print(f"\n启动失败：{error}", file=sys.stderr)
        raise SystemExit(1) from None
