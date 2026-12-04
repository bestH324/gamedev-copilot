PY ?= python
COMPOSE ?= docker compose

.DEFAULT_GOAL := help

.PHONY: help up down logs install migrate seed api test test-int lint

help:
	@echo "make up         起本地依赖（PG16）"
	@echo "make down       停本地依赖"
	@echo "make install    安装项目与开发依赖"
	@echo "make migrate    执行数据库迁移"
	@echo "make seed       种子数据（demo 项目）"
	@echo "make api        起 API（带热重载）"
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

test:
	$(PY) -m pytest

test-int:
	$(PY) -m pytest -m integration

lint:
	$(PY) -m ruff check .
	$(PY) -m mypy apps packages
