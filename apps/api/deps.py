"""API 依赖：路由只拿到 StateStore / Retriever / ArtifactStore 入口，测试可整体替换。"""

from core.artifacts import LocalArtifactStore
from core.commit import CommitWorkspace, workspace_from_settings
from core.indexer import DbCodeIndexer
from core.retrieval import Retriever
from core.statestore import StateStore
from shared.settings import get_settings


def get_state_store() -> StateStore:
    return StateStore()


def get_artifacts() -> LocalArtifactStore:
    return LocalArtifactStore(get_settings().artifacts_dir)


def get_commit_workspace() -> CommitWorkspace:
    """提交落点（源仓库 + 本地裸仓库）；测试可整体替换成临时目录。"""
    return workspace_from_settings()


def get_retriever() -> Retriever:
    settings = get_settings()
    return Retriever(
        DbCodeIndexer(max_file_bytes=settings.index_max_file_bytes),
        settings.demo_repo_dir,
        budget_tokens=settings.context_budget_tokens,
        top_k=settings.retrieval_top_k,
    )
