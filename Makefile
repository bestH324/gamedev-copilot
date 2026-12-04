PY ?= python
COMPOSE ?= docker compose

.DEFAULT_GOAL := help

.PHONY: help up down logs install migrate seed api run-task review review-check commit model-stub index test test-int lint

help:
	@echo "make up         起本地依赖（PG16）"
	@echo "make down       停本地依赖"
	@echo "make install    安装项目与开发依赖（含 gdc 命令）"
	@echo "make migrate    执行数据库迁移"
	@echo "make seed       种子数据（demo 项目 + demo 目标仓库 + 代码索引）"
	@echo "make api        起 API（带热重载）"
	@echo "make run-task   顺序跑 N1/N2/N6：make run-task ID=<task_id>"
	@echo "make review     跑 R1/R2/R6 + G2：make review ID=<task_id>"
	@echo "make review-check 离线评审一个 patch：make review-check PATCH=<path>"
	@echo "make commit     跑 G1/G3/G4/G6（分支/提交/PR）：make commit ID=<task_id>"
	@echo "make model-stub 起本地 OpenAI 兼容网关（离线联调真实 HTTP 路径）"
	@echo "make index      tree-sitter 重建代码索引（第六步）"
	@echo "make test       跑单元测试（不需要数据库）"
	@echo "make test-int   跑集成测试（需要本地 PG）"
	@echo "make lint       ruff + mypy"

up:
	$(COMPOSE) up -d postgres

down:
	$(COMPOSE) down

logs:
	$(COMPOSE) logs -f postgres

install:
	$(PY) -m pip install -e ".[dev]"

migrate:
	$(PY) -m alembic upgrade head

seed:
	$(PY) scripts/seed.py

api:
	$(PY) -m uvicorn api.main:app --reload --loop shared.eventloop:selector_loop_factory --host $${GDC_API_HOST:-127.0.0.1} --port $${GDC_API_PORT:-8080}

run-task:
	$(PY) -m cli.main task run $(ID)

review:
	$(PY) -m cli.main review run $(ID)

review-check:
	$(PY) -m cli.main review check --patch $(PATCH)

commit:
	$(PY) -m cli.main commit run $(ID)

model-stub:
	$(PY) scripts/dev_openai_stub.py

index:
	$(PY) -m cli.main index build

test:
	$(PY) -m pytest

test-int:
	$(PY) -m pytest -m integration

lint:
	$(PY) -m ruff check .
	$(PY) -m mypy apps packages
