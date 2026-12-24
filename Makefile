# PtahCAD: compiler (Python), studio API (FastAPI) and studio front end (Dioxus).
UV ?= uv
FRONT_DIST := frontend/target/dx/ptahcad-studio/release/web/public

.PHONY: setup check check-compiler check-backend check-frontend check-firmware check-placer dev-api dev-front build-front serve serve-online clean

setup:            ## Install every toolchain dependency
	cd compiler && $(UV) sync --all-extras
	cd backend && $(UV) sync
	rustup target add wasm32-unknown-unknown thumbv6m-none-eabi
	@echo "Front end: install the Dioxus CLI with 'cargo install dioxus-cli' (dx)."

check: check-compiler check-backend check-frontend check-firmware check-placer   ## Every quality gate

check-compiler:
	cd compiler && $(MAKE) check

check-backend:
	cd backend && $(UV) run ruff check src tests && $(UV) run ruff format --check src tests
	cd backend && $(UV) run mypy && $(UV) run pytest -q

check-frontend:
	cd frontend && cargo fmt --check && cargo clippy --target wasm32-unknown-unknown -- -D warnings

check-firmware:   ## The program of the boards, tried on a simulated chip
	cd firmware && $(MAKE) check

check-placer:     ## The placer of the boards, which the compiler carries as WebAssembly
	cd placer && $(MAKE) check

dev-api:          ## API on http://127.0.0.1:8000, no sign-in (agent needs ANTHROPIC_API_KEY)
	cd backend && PTAHCAD_AUTH=off $(UV) run uvicorn studio_api.main:app --reload --port 8000

dev-front:        ## Front end with hot reload on http://127.0.0.1:8080, /api proxied to dev-api
	cd frontend && dx serve --platform web

build-front:      ## Optimised web bundle
	cd frontend && dx build --platform web --release

serve: build-front   ## One server for the API and the built front end, on this computer only
	cd backend && PTAHCAD_AUTH=off PTAHCAD_STATIC_DIR=$(abspath $(FRONT_DIST)) $(UV) run ptahcad-studio-api

serve-online: build-front   ## Same, with sign-in, for a server reached from elsewhere
	cd backend && PTAHCAD_STATIC_DIR=$(abspath $(FRONT_DIST)) $(UV) run ptahcad-studio-api

clean:
	rm -rf frontend/target backend/.venv compiler/.venv
