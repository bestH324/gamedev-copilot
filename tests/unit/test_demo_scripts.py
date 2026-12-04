"""第十一步脚本的单元测试：一键演示的启动前检查、种子定义与录屏合成。

这些脚本不是包，用 `importlib` 按文件加载；只测纯函数与数据定义，
不起 docker、不连数据库（真跑一遍由 `make demo` 负责）。
"""

import importlib.util
import socket
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _load(name: str):
    path = ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"gdc_scripts_{name}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


demo = _load("demo")
seed_history = _load("seed_history")
demo_record = _load("demo_record")


def test_port_busy_detects_bound_socket() -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        port = sock.getsockname()[1]
        assert demo._port_busy("127.0.0.1", port) is True


def test_port_busy_is_false_on_free_port() -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    assert demo._port_busy("127.0.0.1", port) is False


def test_capture_reports_missing_command() -> None:
    with pytest.raises(demo.DemoError, match="未找到命令"):
        demo._capture(["gdc-not-a-real-command"])


def test_capture_runs_real_command() -> None:
    code, output = demo._capture([sys.executable, "-c", "print('ok')"])
    assert code == 0
    assert output == "ok"


def test_missing_deps_empty_in_dev_environment() -> None:
    # make demo 的前置检查：开发环境里这些依赖必须齐
    assert demo._missing_deps() == []


def test_ensure_env_file_copies_template_once(tmp_path, monkeypatch) -> None:
    template = tmp_path / ".env.example"
    template.write_text("GDC_ENV=dev\n", encoding="utf-8")
    env = tmp_path / ".env"
    monkeypatch.setattr(demo, "ENV_FILE", env)
    monkeypatch.setattr(demo, "ENV_TEMPLATE", template)

    demo._ensure_env_file()
    assert env.read_text(encoding="utf-8") == "GDC_ENV=dev\n"

    # 已有 .env 时不覆盖用户改过的配置
    env.write_text("GDC_ENV=prod\n", encoding="utf-8")
    demo._ensure_env_file()
    assert env.read_text(encoding="utf-8") == "GDC_ENV=prod\n"


def test_ensure_env_file_requires_template(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(demo, "ENV_FILE", tmp_path / ".env")
    monkeypatch.setattr(demo, "ENV_TEMPLATE", tmp_path / ".env.example")
    with pytest.raises(demo.DemoError, match="缺少 .env"):
        demo._ensure_env_file()


def test_history_seeds_exactly_two_tasks() -> None:
    assert len(seed_history.HISTORY) == 2
    keys = {item.key for item in seed_history.HISTORY}
    assert keys == {"history-1", "history-2"}
    for item in seed_history.HISTORY:
        assert item.title and item.requirement
        assert "冷" in item.title  # 与 Mock 补丁同一主题，演示时 diff 对得上


def test_history_idempotency_prefix_is_stable() -> None:
    # 改了前缀会重复造历史任务，所以钉住
    assert seed_history.IDEMPOTENCY_PREFIX == "gdc:seed:history"


def test_free_port_is_available() -> None:
    port = demo_record._free_port()
    assert isinstance(port, int)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", port))


def test_assemble_writes_gif(tmp_path, monkeypatch) -> None:
    from PIL import Image, ImageDraw

    frames = []
    names = []
    for index in range(2):
        path = tmp_path / f"src-{index}.png"
        image = Image.new("RGB", (320, 200), (250, 250, 250))
        draw = ImageDraw.Draw(image)
        draw.rectangle([10 + index * 60, 20, 90 + index * 60, 120], fill=(20, 90, 160))
        draw.text((14, 150), f"step {index}", fill=(10, 10, 10))
        image.save(path)
        frames.append(path.read_bytes())
        names.append(f"frame-{index}")

    monkeypatch.setattr(demo_record, "DATA", tmp_path)
    out = tmp_path / "walkthrough.gif"
    demo_record._assemble(frames, names, out, frame_ms=200)

    assert out.exists()
    with Image.open(out) as gif:
        assert gif.format == "GIF"
        assert gif.n_frames == 2
        assert gif.info["loop"] == 0
    assert (tmp_path / "demo-frames" / "01.png").exists()


def test_assemble_rejects_empty_frame_list(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(demo_record, "DATA", tmp_path)
    with pytest.raises(demo_record.RecordError, match="一帧都没截到"):
        demo_record._assemble([], [], tmp_path / "empty.gif", frame_ms=100)
