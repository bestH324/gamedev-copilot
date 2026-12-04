"""录一段演示屏（第 16.2 章第十一步「录一段屏做备份」）。

不依赖人手：用无头 Edge + CDP 真的点一遍 16.4 的演示脚本，逐帧截图后合成 GIF。
需要服务已经在跑（`make demo` 或 `python scripts/demo.py`）。

用法：
    python scripts/demo_record.py                       # 全流程，含新建任务
    python scripts/demo_record.py --tour-only           # 只逛历史任务，不新建
    python scripts/demo_record.py --url http://127.0.0.1:8090/ui/

产物：
    docs/demo-walkthrough.gif   备份录屏（进仓库）
    data/demo-frames/*.png      单帧，方便单独取图
"""

import argparse
import asyncio
import base64
import contextlib
import json
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
# 录屏进仓库（备份用），单帧留在 data/ 下（本地调试用）
DEFAULT_OUT = ROOT / "docs" / "demo-walkthrough.gif"
EDGE_CANDIDATES = (
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
    Path("/usr/bin/microsoft-edge"),
    Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
)
DEMO_REQUIREMENT = "把冷却下限补上，避免技能面板出现负的剩余时间"


class RecordError(RuntimeError):
    """录屏失败：带上下文，方便对着界面排查。"""


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _find_edge() -> Path:
    for candidate in EDGE_CANDIDATES:
        if candidate.exists():
            return candidate
    raise RecordError("没找到 Edge；用 --edge 指定浏览器可执行文件")


def _wait_devtools(port: int, seconds: float = 30.0) -> None:
    import httpx

    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            httpx.get(f"http://127.0.0.1:{port}/json/version", timeout=1)
            return
        except Exception:  # noqa: BLE001 - 浏览器还没起来
            time.sleep(0.2)
    raise RecordError("等不到浏览器的调试端口：确认 Edge 能正常启动")


class Recorder:
    def __init__(self, ws) -> None:
        self.ws = ws
        self.next_id = 0
        self.frames: list[bytes] = []
        self.names: list[str] = []

    async def send(self, method: str, params: dict | None = None) -> dict:
        self.next_id += 1
        msg_id = self.next_id
        payload = {"id": msg_id, "method": method, "params": params or {}}
        await self.ws.send(json.dumps(payload))
        while True:
            raw = json.loads(await self.ws.recv())
            if raw.get("id") == msg_id:
                if "error" in raw:
                    raise RecordError(f"{method} 失败：{raw['error']}")
                return raw.get("result", {})

    async def eval(self, expression: str):
        result = await self.send(
            "Runtime.evaluate",
            {"expression": expression, "returnByValue": True, "awaitPromise": True},
        )
        if "exceptionDetails" in result:
            raise RecordError(f"JS 异常：{result['exceptionDetails'].get('text')}")
        return result.get("result", {}).get("value")

    async def wait_for(self, expression: str, seconds: float = 8.0) -> None:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if await self.eval(f"!!({expression})"):
                return
            await asyncio.sleep(0.25)
        raise RecordError(f"等不到界面状态：{expression}")

    async def shot(self, name: str) -> None:
        data = await self.send("Page.captureScreenshot", {"format": "png"})
        self.frames.append(base64.b64decode(data["data"]))
        self.names.append(name)
        print(f"      帧 {len(self.frames):02d}  {name}", flush=True)


async def _walk(cdp: Recorder, url: str, tour_only: bool) -> None:
    await cdp.send("Page.enable")
    await cdp.send("Runtime.enable")
    await cdp.send("Network.enable")
    await cdp.send("Network.setCacheDisabled", {"cacheDisabled": True})
    await cdp.send(
        "Emulation.setDeviceMetricsOverride",
        {"width": 1680, "height": 1000, "deviceScaleFactor": 1, "mobile": False},
    )
    await cdp.send("Page.navigate", {"url": url})
    await cdp.wait_for("document.getElementById('task-list')")
    await asyncio.sleep(2.0)
    await cdp.shot("01-工作台落地：2 条历史任务 + 三栏")

    # 第 1 步：选第二条历史任务（首条会被自动选中），看节点画布
    await cdp.eval(
        "(() => { const items = document.querySelectorAll('#task-list .task-item');"
        " const target = items[1] || items[0]; if (target) target.click(); })()"
    )
    await cdp.wait_for("document.querySelectorAll('.node-card').length > 0")
    await asyncio.sleep(0.8)
    await cdp.shot("02-节点画布：12 个节点与链路")

    # 第 2 步：点 N1 下钻，看概览
    await cdp.eval("document.querySelector('.node-card[data-node=\"N1\"]')?.click()")
    await cdp.wait_for(
        "document.querySelector('#detail-view')"
        " && !document.getElementById('detail-view').hidden"
    )
    await asyncio.sleep(0.8)
    await cdp.shot("03-下钻 N1：概览")

    # 第 3 步：N1 的输入（上下文清单）
    await cdp.eval("document.querySelector('[data-dtab=\"input\"]')?.click()")
    await asyncio.sleep(0.5)
    await cdp.shot("04-N1 输入：上下文清单与预算")

    # 第 4 步：N2 的输出（diff 预览）
    await cdp.eval("document.getElementById('node-back')?.click()")
    await asyncio.sleep(0.5)
    await cdp.eval("document.querySelector('.node-card[data-node=\"N2\"]')?.click()")
    await asyncio.sleep(0.6)
    await cdp.eval("document.querySelector('[data-dtab=\"output\"]')?.click()")
    await asyncio.sleep(0.5)
    await cdp.shot("05-N2 输出：可应用的 diff")

    # 第 5 步：交付报告与 PR.md
    await cdp.eval("document.getElementById('node-back')?.click()")
    await asyncio.sleep(0.4)
    await cdp.eval("document.querySelector('[data-tab=\"delivery\"]')?.click()")
    await asyncio.sleep(0.8)
    await cdp.shot("06-交付报告与 PR.md")

    if tour_only:
        return

    # 第 6 步：在右侧对话里新建任务
    await cdp.eval("document.querySelector('[data-mode=\"create\"]')?.click()")
    await asyncio.sleep(0.3)
    await cdp.eval("document.querySelector('[data-tab=\"timeline\"]')?.click()")
    await cdp.eval(
        "(() => { const box = document.getElementById('chat-text');"
        f" box.value = {json.dumps(DEMO_REQUIREMENT)};"
        " document.getElementById('chat-form').requestSubmit(); })()"
    )
    await cdp.wait_for("document.getElementById('task-title').textContent.trim().length > 0")
    await asyncio.sleep(0.6)
    await cdp.shot("07-对话建任务：一句需求出任务卡")

    # 第 7 步：跑代码链路（状态会自己变绿）
    await cdp.eval("document.querySelector('#task-actions [data-action=\"run\"]')?.click()")
    await asyncio.sleep(5.0)
    await cdp.shot("08-运行代码链路：N1/N2/N6 完成")

    await cdp.eval("document.querySelector('#task-actions [data-action=\"review\"]')?.click()")
    await asyncio.sleep(3.0)
    await cdp.shot("09-评审与门禁：R1/R2/R6 + G2")

    await cdp.eval("document.querySelector('#task-actions [data-action=\"commit\"]')?.click()")
    await asyncio.sleep(4.0)
    await cdp.eval("document.querySelector('[data-tab=\"delivery\"]')?.click()")
    await asyncio.sleep(0.8)
    await cdp.shot("10-提交与 PR：TraceID 与回滚命令")


def _assemble(frames: list[bytes], names: list[str], out: Path, frame_ms: int) -> None:
    from PIL import Image

    if not frames:
        raise RecordError("一帧都没截到")
    out.parent.mkdir(parents=True, exist_ok=True)
    DATA.mkdir(parents=True, exist_ok=True)
    frames_dir = DATA / "demo-frames"
    frames_dir.mkdir(exist_ok=True)

    images = []
    for index, (data, _name) in enumerate(zip(frames, names, strict=True), start=1):
        raw = frames_dir / f"{index:02d}.png"
        raw.write_bytes(data)
        image = Image.open(raw).convert("RGB")
        width = 1120
        height = round(image.height * width / image.width)
        images.append(image.resize((width, height), Image.LANCZOS))

    # 一模一样的相邻帧合并成一帧（把停留时间加过去），避免 GIF 帧数与界面对不上
    unique = []
    durations: list[int] = []
    for image in images:
        if unique and image.tobytes() == unique[-1].tobytes():
            durations[-1] += frame_ms
            continue
        unique.append(image)
        durations.append(frame_ms)

    # 每帧独立调色板：共用一套会把细微差异压平，PIL 还会把"看起来一样"的帧再合并
    quantized = [
        image.quantize(colors=128, method=Image.Quantize.MEDIANCUT) for image in unique
    ]
    quantized[0].save(
        out,
        save_all=True,
        append_images=quantized[1:],
        duration=durations,
        loop=0,
        optimize=True,
    )
    size_kb = out.stat().st_size / 1024
    try:
        shown = out.relative_to(ROOT).as_posix()
    except ValueError:  # 输出到仓库外时照原样打印
        shown = out.as_posix()
    print(f"==> 录屏 {shown}（{len(quantized)} 帧，{size_kb:.0f} KB）")


async def main_async(args) -> int:
    import httpx
    import websockets

    edge = Path(args.edge) if args.edge else _find_edge()
    port = args.devtools_port or _free_port()
    profile = Path(tempfile.mkdtemp(prefix="gdc-record-"))
    url = args.url
    print(f"==> 录屏：{url}")
    print(f"    浏览器 {edge.name}  调试端口 {port}")

    proc = subprocess.Popen(
        [
            str(edge),
            "--headless=new",
            f"--remote-debugging-port={port}",
            f"--user-data-dir={profile}",
            "--window-size=1680,1000",
            "--hide-scrollbars",
            "--disable-gpu",
            "--no-first-run",
            "--no-default-browser-check",
            url,
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        _wait_devtools(port)
        page = None
        for _ in range(50):
            tabs = httpx.get(f"http://127.0.0.1:{port}/json/list", timeout=2).json()
            pages = [item for item in tabs if item.get("type") == "page"]
            if pages:
                page = pages[0]
                break
            await asyncio.sleep(0.2)
        if page is None:
            raise RecordError("浏览器没有打开页面")

        async with websockets.connect(page["webSocketDebuggerUrl"], max_size=None) as ws:
            cdp = Recorder(ws)
            await _walk(cdp, url, args.tour_only)
            _assemble(cdp.frames, cdp.names, Path(args.out), args.frame_ms)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:  # pragma: no cover - 兜底
            proc.kill()
    return 0


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            with contextlib.suppress(OSError, ValueError):
                reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="按 16.4 演示脚本自动录屏")
    parser.add_argument("--url", default="http://127.0.0.1:8080/ui/")
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument("--edge", default=None, help="浏览器可执行文件路径")
    parser.add_argument("--devtools-port", type=int, default=0)
    parser.add_argument("--frame-ms", type=int, default=1500, help="每帧停留毫秒")
    parser.add_argument("--tour-only", action="store_true", help="只逛历史任务，不新建")
    args = parser.parse_args(argv)

    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())  # type: ignore[attr-defined]
    try:
        return asyncio.run(main_async(args))
    except RecordError as error:
        print(f"\n录屏失败：{error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
