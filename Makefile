SHELL := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c
.DEFAULT_GOAL := help

CONTAINER_ENGINE ?= podman
CONTAINER_IMAGE  ?= localhost/cuore-iso-test:latest

# Cuore's signed package repository to build from. Empty, the default, uses the
# channel's published packages. REPO=../cuore-pkgs/out builds from a local copy
# (cuore-pkgs/bin/build writes it); that is never the default, because a stale
# folder then builds an old Cuore signed with the development key and says
# nothing.
REPO ?=
CHANNEL ?= stable

# Our own scripts. Upstream's code keeps upstream's conventions and is checked
# by upstream's test suite instead (cuore's D67).
OUR_SCRIPTS = tools/rebrand tools/upstream-pick tools/shellcheck-all tools/po-update tests/all $(wildcard tests/*-test.sh)

include tools.mk

.PHONY: help
help: ## Show this help
	@grep -hE '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | sed -E 's/^([a-z-]+):.*## /\1\t/' | sort | awk -F'\t' '{printf "  %-16s %s\n", $$1, $$2}'

.PHONY: lint
lint: $(SHFMT_STAMP) $(SHELLCHECK_STAMP) ## shellcheck and shfmt on our scripts; shellcheck on all against its baseline
	$(SHELLCHECK) $(OUR_SCRIPTS)
	$(SHFMT) -d $(OUR_SCRIPTS)
	SHELLCHECK=$(SHELLCHECK) tools/shellcheck-all

.PHONY: test
test: ## Run our tests and upstream's unit tests in an Arch container (no network)
	$(CONTAINER_ENGINE) build -q -t $(CONTAINER_IMAGE) -f tests/Containerfile . >/dev/null
	$(CONTAINER_ENGINE) run --rm --network=none $(CONTAINER_IMAGE)

.PHONY: test-local
test-local: ## Run our own tests directly (throwaway folders; changes nothing)
	bash tests/all

.PHONY: security
security: $(GITLEAKS_STAMP) ## Scan the tree and history for secrets
	$(GITLEAKS) dir --no-banner --redact --config .gitleaks.toml .
	$(GITLEAKS) git --no-banner --redact --config .gitleaks.toml .

.PHONY: iso
iso: ## Build the ISO in a rootless container into release/ (REPO=, CHANNEL=stable|rc|edge)
	bin/cuore-iso-make --no-boot-offer $(if $(filter-out stable,$(CHANNEL)),--$(CHANNEL)) $(if $(REPO),--repo $(REPO))

.PHONY: vm-test
vm-test: ## Install the newest ISO in a VM from a cidata drive and check it (ISO=, ENCRYPT=true|false, EXTRAS=a,b, THEME=, TEXT_SIZE=, POINTER_SIZE=)
	CUORE_INTEGRATION_ENCRYPT=$(or $(ENCRYPT),true) CUORE_INTEGRATION_EXTRAS=$(EXTRAS) \
		CUORE_INTEGRATION_THEME=$(or $(THEME),cuore) CUORE_INTEGRATION_TEXT_SIZE=$(or $(TEXT_SIZE),12) \
		CUORE_INTEGRATION_POINTER_SIZE=$(or $(POINTER_SIZE),24) \
		test/integration $(or $(ISO),$(lastword $(sort $(wildcard release/*.iso)))) --no-preview

.PHONY: check
check: lint test security ## Everything a change needs to pass
