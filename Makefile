MAKEFLAGS += --warn-undefined-variables

.ONESHELL:
.SHELLFLAGS := -o errtrace -o pipefail -o noclobber -o errexit -o nounset -c
SHELL := bash

XDG_CONFIG_HOME ?=
XDG_STATE_HOME ?=
CONFIG_DIR := $(or $(XDG_CONFIG_HOME),$(HOME)/.config)/openwrt-infra
export OPENWRT_CONFIG ?= $(CONFIG_DIR)/source/chezmoi.toml
STATE_DIR := $(or $(XDG_STATE_HOME),$(HOME)/.local/state)/openwrt-infra
CHEZMOI = chezmoi --source "$(CURDIR)/chezmoi" --config "$(OPENWRT_CONFIG)" \
	--destination "$(CONFIG_DIR)" --persistent-state "$(STATE_DIR)/chezmoi.boltdb"
deploy ?= openwrt-files
args ?=
ADBLOCK_BRANCH ?= openwrt-25.12
RUFF_VERSION ?= 0.17.8
RUFF ?= uvx ruff@$(RUFF_VERSION)

PRE_COMMIT_VERSION ?= 4.7
PRE_COMMIT ?= uvx pre-commit@$(PRE_COMMIT_VERSION)

# every script is POSIX sh (#!/bin/sh), so the dialect is forced
SHELL_SCRIPTS := $(wildcard *.sh tests/*.sh)
# the config examples are shell too; their variables are read by the
# scripts that source them, hence SC2034 (unused) is off for them
CONF_EXAMPLES := $(wildcard *.conf.example)

ARGS ?=


##@ General


.DEFAULT_GOAL := help
.PHONY: help
help: ## Display this help screen
	@awk 'BEGIN {FS = ":.*##"; printf "\nUsage:\n  make \033[36m<target>\033[0m\n"} \
		/^[a-zA-Z_0-9\-\\.%]+:.*?##/ { printf "  \033[36m%-20s\033[0m %s\n", $$1, $$2 } \
		/^##@/ { printf "\n\033[1m%s\033[0m\n", substr($$0, 5) } ' $(MAKEFILE_LIST)


##@ Router configuration


.PHONY: config.check config.status config.apply config.verify
config.check: ## Validate the inventory and render privately without applying
config.check config.status config.apply config.verify:
	@python3 -B infra/inventory.py "$(OPENWRT_CONFIG)"
	$(CHEZMOI) dump --format json | python3 -B infra/check_clients.py "$(CONFIG_DIR)" "$@"
	if [[ "$@" == config.check ]]; then exit 0; fi
	mkdir -p -m 700 "$(STATE_DIR)"
	if [[ "$@" == config.apply ]]; then
		mkdir -p -m 700 "$(CONFIG_DIR)"
	fi
	$(CHEZMOI) $(@:config.%=%)

config.status: ## List changed local files without showing contents
config.apply: ## Apply the OpenWrt templates locally
config.verify: ## Check the installed files against the OpenWrt templates

infra.openwrt.%: export OPENWRT_TARGET = $*
infra.openwrt.%: export OPENWRT_DEPLOY = $(deploy)
infra.openwrt.%: ## Run one pyinfra deploy on the exact SSH alias (args=--dry to preview)
	@[[ "$$OPENWRT_CONFIG" = /* ]] || export OPENWRT_CONFIG="$$PWD/$$OPENWRT_CONFIG"
	case "$$OPENWRT_DEPLOY" in
		openwrt-files|openwrt-adblock) ;;
		*) echo "Select deploy=openwrt-files or deploy=openwrt-adblock" >&2; exit 2 ;;
	esac
	cd infra
	# Only an unset key enables discovery. An empty override keeps the current agent.
	if [[ -z "$${PYINFRA_SSH_KEY+x}" ]]; then
		PYINFRA_SSH_KEY=$$(python3 -B ssh_agent_key.py)
	fi
	set -- pyinfra openwrt.py "deploys/$$OPENWRT_DEPLOY.py" $(args)
	if [[ -n "$$PYINFRA_SSH_KEY" ]]; then
		export PYINFRA_SSH_KEY
		exec ssh-agent bash -ec 'ssh-add -q "$$PYINFRA_SSH_KEY"; exec "$$@"' bash "$$@"
	fi
	exec "$$@"

.PHONY: openwrt.adblock-feeds
openwrt.adblock-feeds: ## Regenerate the adblock feed list from upstream and the local overlay
	infra/scripts/make-adblock-feeds.sh -b "$(ADBLOCK_BRANCH)" $(args)


##@ Lint


.PHONY: lint
lint: lint.shellcheck lint.ruff lint.pre-commit ## Run all linters

.PHONY: lint.shellcheck
lint.shellcheck: ## Run shellcheck on every script and config example
	shellcheck --format=gcc -s sh $(SHELL_SCRIPTS)
	shellcheck --format=gcc -s sh -e SC2034 $(CONF_EXAMPLES)
	shellcheck -s sh infra/scripts/*.sh infra/scripts/tests/*.sh infra/files/openwrt/usr/bin/*.sh \
		infra/files/openwrt/etc/hotplug.d/*/* infra/files/openwrt/etc/nut/upssched-cmd

.PHONY: lint.ruff
lint.ruff: ## Check Python syntax, style and imports
	$(RUFF) check --select E4,E7,E9,F,I,UP infra tests
	$(RUFF) format --check infra tests

.PHONY: lint.pre-commit
lint.pre-commit: ## Run the pre-commit hooks on every file
	$(PRE_COMMIT) run --all-files $(ARGS)


##@ Test


.PHONY: test
test: ## Run offline script, inventory and file planning tests
	tests/smoke.sh
	infra/scripts/tests/make-adblock-feeds.sh
	python3 -IB -m unittest discover -s tests -p 'test_*.py'

.PHONY: test.config
test.config: ## Render sample configurations with chezmoi in isolation
	python3 -IB tests/render.py
