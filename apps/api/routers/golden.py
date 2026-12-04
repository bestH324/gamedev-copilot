"""Golden Set 回归接口（第 16.2 章第十步）。

`GET /v1/golden` 返回清单本身（版本 + 用例），`POST /v1/golden/run` 跑一遍
确定性回归。回归不写库、不调模型，重复执行结果稳定，所以没有"最近一次结果"
的持久化——界面按需触发即可。
"""

from fastapi import APIRouter

from core.golden import GoldenRun, GoldenSet, load_golden_set, run_golden_set

router = APIRouter(prefix="/v1/golden", tags=["golden"])


@router.get("", response_model=GoldenSet, summary="Golden Set 清单")
async def get_golden_set() -> GoldenSet:
    return load_golden_set()


@router.post("/run", response_model=GoldenRun, summary="跑一次 Golden Set 回归")
async def run_golden() -> GoldenRun:
    return run_golden_set()
