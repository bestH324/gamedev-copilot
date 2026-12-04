"""节点执行器测试：顺序、事件、失败重试一次。"""

import pytest
from support import TASK_ID, FakeStateStore, event_types

from chain.executor import NodeExecutionError, NodeExecutor
from chain.state import ChainState
from core.codegen import NodeProduct
from shared.enums import EventType


class FlakyNode:
    node_id = "N2"
    title = "偶发失败节点"

    def __init__(self) -> None:
        self.calls = 0

    async def run(self, state: ChainState) -> NodeProduct:
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("第一次失败")
        return NodeProduct(node=self.node_id, summary="第二次成功")


class AlwaysFailingNode:
    node_id = "N3"
    title = "总是失败节点"

    async def run(self, state: ChainState) -> NodeProduct:
        raise ValueError("永远失败")


def _state() -> ChainState:
    return ChainState(
        task_id=TASK_ID,
        task_no="TASK-8C1D2A44",
        trace_id="GDC-TASK-8C1D2A44-a1b2c3d",
        title="修复技能冷却负值导致的空引用",
        requirement="技能冷却为负时读取剩余时间会空引用",
    )


async def test_retries_once_and_writes_completed_event() -> None:
    store = FakeStateStore()
    node = FlakyNode()

    records = await NodeExecutor(store, chain_id="chain.codegen").run(
        TASK_ID, [node], _state()
    )

    assert event_types(store) == [
        EventType.TASK_CREATED.value,
        EventType.NODE_STARTED.value,
        EventType.NODE_FAILED.value,
        EventType.NODE_STARTED.value,
        EventType.NODE_COMPLETED.value,
    ]
    assert node.calls == 2
    assert len(records) == 1
    assert records[0].attempts == 2
    assert records[0].metrics["attempts"] == 2
    assert records[0].metrics["duration_ms"] >= 0

    failures = [event for event in store.events_log if event.type == "NodeFailed"]
    assert [event.attempt for event in failures] == [1]
    completed = store.events_log[-1]
    assert completed.payload["node"] == "N2"
    assert completed.payload["status"] == "succeeded"


async def test_raises_after_second_failure_and_stops() -> None:
    store = FakeStateStore()
    node = AlwaysFailingNode()

    with pytest.raises(NodeExecutionError) as excinfo:
        await NodeExecutor(store, chain_id="chain.codegen").run(
            TASK_ID, [node], _state()
        )

    assert excinfo.value.node_id == "N3"
    assert excinfo.value.attempts == 2
    assert event_types(store) == [
        EventType.TASK_CREATED.value,
        EventType.NODE_STARTED.value,
        EventType.NODE_FAILED.value,
        EventType.NODE_STARTED.value,
        EventType.NODE_FAILED.value,
    ]
    failures = [event for event in store.events_log if event.type == "NodeFailed"]
    assert [event.payload["retryable"] for event in failures] == [True, False]
