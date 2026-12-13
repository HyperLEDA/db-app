install:
	uv sync

install-dev:
	uv sync --all-extras

MIGRATIONS_DIR = postgres/migrations

check-migrations:
	@invalid=$$( \
		ls $(MIGRATIONS_DIR) \
		| grep -vE '^V[0-9]{3}__[A-Za-z0-9_]+\.sql$$' \
		|| true \
	); \
	dups=$$( \
		ls $(MIGRATIONS_DIR) \
		| sed -n 's/^V\([0-9]\{3\}\)__.*/\1/p' \
		| sort \
		| uniq -d \
	); \
	if [ -n "$$invalid" ]; then \
		echo "Invalid migration names:"; \
		echo "$$invalid"; \
		exit 1; \
	fi; \
	if [ -n "$$dups" ]; then \
		echo "Duplicate migration versions:"; \
		echo "$$dups"; \
		exit 1; \
	fi; \

check-schema:
	docker compose stop ledadb
	docker compose rm -f -v ledadb
	docker compose up -d --wait ledadb
	STORAGE_ENDPOINT=localhost \
	STORAGE_PORT=6432 \
	STORAGE_DBNAME=leda \
	STORAGE_USER=leda \
	STORAGE_PASSWORD=$${POSTGRES_PASSWORD:-password} \
	uv run migrate
	bunx schemalint@2.3.2

check:
	@output=$$(copier check-update --answers-file .template.yaml 2>&1) || true; \
	if echo "$$output" | grep -q "up-to-date"; then \
		true; \
	elif echo "$$output" | grep -q "New template version"; then \
		echo "Template update available, run make update-template"; \
	else \
		echo "$$output"; \
	fi

	@find . \
		-name "*.py" \
		-not -path "./.venv/*" \
		-not -path "./.git/*" \
		-exec uv run python -m py_compile {} +
	@echo "Compilation ok."

	@uv run ruff format \
		--quiet \
		--config=pyproject.toml \
		--check
	@echo "Formatting ok."

	@uv run ruff check \
		--quiet \
		--config=pyproject.toml
	@echo "Linter ok."

	@uv run python scripts/run_custom_checks.py
	@echo "Custom linter ok."

	@output=$$(uv run lint-imports 2>&1); exit_code=$$?; \
	if [ $$exit_code -ne 0 ]; then echo "$$output"; fi; \
	exit $$exit_code
	@echo "Import contracts ok."

	@output=$$(uv run basedpyright 2>&1); exit_code=$$?; \
	if [ $$exit_code -ne 0 ]; then echo "$$output"; fi; \
	exit $$exit_code
	@echo "Typechecking ok."

	@$(MAKE) check-migrations
	@echo "Migrations ok."

	@docker info >/dev/null 2>&1 || { \
		echo "Docker is not running. Start Docker and retry to run test suite."; \
		exit 1; \
	}

	@$(MAKE) test

	@echo "Testing ok."

test:
	@uv run pytest \
		--config-file=pyproject.toml \
		--quiet \
		-n auto \
		--maxprocesses=4 \
		--dist loadscope \
		tests

fix:
	@uv run ruff format \
		--quiet \
		--config=pyproject.toml

	@uv run ruff check \
		--quiet \
		--config=pyproject.toml \
		--fix

check-deadcode:
	@uvx vulture

wheel:
	uv build --wheel

new-branch:
	@read -p "Branch name: " branch_name && \
	branch_name=$${branch_name// /-} && \
	base=$$(git remote show origin | sed -n '/HEAD branch/s/.*: //p') && \
	echo "Selecting $$base branch as default" && \
	git fetch origin $$base && \
	git checkout -b $$branch_name origin/$$base && \
	git push -u origin $$branch_name

update-template:
	copier update \
		--skip-answered \
		--conflict inline \
		--answers-file .template.yaml

## General targets

adminapi:
	STORAGE_ENDPOINT=localhost \
	STORAGE_PASSWORD=password \
	CLIENTS_ADS_TOKEN=token \
	AUTH_ENABLED=false \
	uv run adminapi

adminapi-dev:
	set -a && source .env.local && set +a && make adminapi

adminapi-watch:
	STORAGE_ENDPOINT=localhost \
	STORAGE_PASSWORD=password \
	CLIENTS_ADS_TOKEN=token \
	AUTH_ENABLED=false \
	uv run watchfiles --filter python 'uv run adminapi' app

dataapi:
	STORAGE_ENDPOINT=localhost \
	STORAGE_PASSWORD=password \
	uv run dataapi

dataapi-watch:
	STORAGE_ENDPOINT=localhost \
	STORAGE_PASSWORD=password \
	SERVER_PORT=8081 \
	uv run watchfiles --filter python 'uv run dataapi' app

fieldapi:
	uv run fieldapi

start-db:
	docker-compose up -d

stop-db:
	docker-compose down

restart-db:
	make stop-db
	make start-db

start-prefect:
	uv run prefect server start

start-tasks:
	PREFECT_API_URL=http://127.0.0.1:4200/api \
	STORAGE_ENDPOINT=localhost \
	STORAGE_PASSWORD=password \
	TASKS_DOCKER_HOST=host.docker.internal \
	TASKS_WORK_POOL_NAME=leda-docker \
	TASKS_IMAGE=$${TASKS_IMAGE:-db-app-tasks:local} \
	TASKS_WORK_POOL_CONCURRENCY=1 \
	TASKS_DOCKER_NETWORK=bridge \
	TASKS_DOCKER_CONTAINER_PREFIX=tasks-local \
	uv run tasks

cleanup:
	rm -rf .venv .pytest_cache .ruff_cache \
		__pycache__ */__pycache__ \
		.coverage htmlcov

test-regression:
	STORAGE_ENDPOINT=localhost \
	STORAGE_PASSWORD=$${POSTGRES_PASSWORD:-password} \
	uv run tests.py regression-tests
