"""项目接口（第九步）：界面用来选工作空间。

Demo 单用户、单项目，接口只读：`scripts/seed.py` 建 `key=demo` 的项目。
"""

from typing import Annotated

from fastapi import APIRouter, Depends

from api.deps import get_state_store
from api.schemas import ProjectItem, ProjectListResponse
from core.statestore import StateStore

router = APIRouter(prefix="/v1/projects", tags=["projects"])


@router.get("", response_model=ProjectListResponse, summary="项目列表")
async def list_projects(
    store: Annotated[StateStore, Depends(get_state_store)],
) -> ProjectListResponse:
    items = await store.list_projects()
    return ProjectListResponse(items=[ProjectItem.from_view(item) for item in items])
