# GDC 本地 Demo 的常用命令（第 16 章）
# 没有 make 也能跑：每条 recipe 就是一条普通命令，见 README「一键演示」。

PY ?= python
COMPOSE ?= docker compose

# 项目虚拟环境优先：装了 .venv 就直接用它，避免依赖装一处、命令跑另一处
ifeq ($(OS),Windows_NT)
VENV_PY := .venv/Scripts/python.exe
else
VENV_PY := .venv/bin/python
endif
ifneq ($(wildcard $(VENV_PY)),)
PY := $(VENV_PY)
endif

HOST ?= 127.0.0.1
PORT ?= 8080
DEMO_ARGS ?=

.DEFAULT_GOAL := help

.PHONY: help demo bootstrap up down logs install migrate seed seed-history seed-metrics api run-task review review-check commit model-stub index metrics metrics-record metrics-attribute golden test test-int lint

help:
	@echo make demo       一条命令拉起演示：PG + 迁移 + 种子 + 历史任务 + 服务 + 页面
	@echo make bootstrap  建 .venv 并安装依赖（干净机器第一步）
	@echo make up         起本地依赖（PG16）
	@echo make down       停本地依赖
	@echo make install    安装项目与开发依赖（含 gdc 命令）
	@echo make migrate    执行数据库迁移
	@echo make seed       种子数据（demo 项目 + demo 目标仓库 + 代码索引）
	@echo make seed-history 2 个走完整链路的历史任务（可重复执行）
	@echo make seed-metrics 第十步演示数据：上周基线 + 本周成功/失败任务
	@echo make api        起 API（带热重载）
	@echo make run-task   顺序跑 N1/N2/N6：make run-task ID=任务UUID
	@echo make review     跑 R1/R2/R6 + G2：make review ID=任务UUID
	@echo make review-check 离线评审一个 patch：make review-check PATCH=路径
	@echo make commit     跑 G1/G3/G4/G6（分支/提交/PR）：make commit ID=任务UUID
	@echo make model-stub 起本地 OpenAI 兼容网关（离线联调真实 HTTP 路径）
	@echo make index      tree-sitter 重建代码索引（第六步）
	@echo make metrics    四个核心指标：make metrics WINDOW=7d
	@echo make metrics-record 把窗口指标写入 metric_records
	@echo make metrics-attribute 四层归因：make metrics-attribute METRIC=task.success_rate
	@echo make golden     跑 5 个 Golden 用例回归
	@echo make test       跑单元测试（不需要数据库）
	@echo make test-int   跑集成测试（需要本地 PG）
	@echo make lint       ruff + mypy
	@echo.
	@echo 例：make demo DEMO_ARGS=--no-open
	@echo     make demo DEMO_ARGS="--port 8081"

demo:
	$(PY) scripts/demo.py $(DEMO_ARGS)

bootstrap:
	python scripts/bootstrap.py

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

seed-history:
	$(PY) scripts/seed_history.py

seed-metrics:
	$(PY) scripts/seed_metrics.py

api:
	$(PY) -m uvicorn api.main:app --reload --loop shared.eventloop:selector_loop_factory --host $(HOST) --port $(PORT)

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

metrics:
	$(PY) -m cli.main metrics show --window $(or $(WINDOW),7d)

metrics-record:
	$(PY) -m cli.main metrics record --window $(or $(WINDOW),7d)

metrics-attribute:
	$(PY) -m cli.main metrics attribute $(METRIC) --window $(or $(WINDOW),7d)

golden:
	$(PY) -m cli.main golden run

test:
	$(PY) -m pytest

test-int:
	$(PY) -m pytest -m integration

lint:
	$(PY) -m ruff check .
	$(PY) -m mypy apps packages
