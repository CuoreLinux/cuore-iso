# Pinned developer tools. Installed into .tools/bin (gitignored), never system-wide.
# Changing a version here triggers a reinstall. CI uses the same versions.

TOOLS_BIN := $(CURDIR)/.tools/bin

SHFMT_VERSION    := v3.14.1
GITLEAKS_VERSION := v8.30.1


SHFMT    := $(TOOLS_BIN)/shfmt
GITLEAKS := $(TOOLS_BIN)/gitleaks

$(TOOLS_BIN)/.shfmt-$(SHFMT_VERSION):
	@mkdir -p $(TOOLS_BIN)
	GOBIN=$(TOOLS_BIN) go install mvdan.cc/sh/v3/cmd/shfmt@$(SHFMT_VERSION)
	@rm -f $(TOOLS_BIN)/.shfmt-* && touch $@

$(TOOLS_BIN)/.gitleaks-$(GITLEAKS_VERSION):
	@mkdir -p $(TOOLS_BIN)
	GOBIN=$(TOOLS_BIN) go install github.com/zricethezav/gitleaks/v8@$(GITLEAKS_VERSION)
	@rm -f $(TOOLS_BIN)/.gitleaks-* && touch $@

SHFMT_STAMP    := $(TOOLS_BIN)/.shfmt-$(SHFMT_VERSION)
GITLEAKS_STAMP := $(TOOLS_BIN)/.gitleaks-$(GITLEAKS_VERSION)

.PHONY: tools
tools: $(SHFMT_STAMP) $(GITLEAKS_STAMP) ## Install pinned dev tools into .tools/bin

# shellcheck: the official static release, checked against its published sha256.
SHELLCHECK_VERSION := v0.11.0
SHELLCHECK_SHA256  := 8c3be12b05d5c177a04c29e3c78ce89ac86f1595681cab149b65b97c4e227198
SHELLCHECK         := $(TOOLS_BIN)/shellcheck
SHELLCHECK_STAMP   := $(TOOLS_BIN)/.shellcheck-$(SHELLCHECK_VERSION)

$(SHELLCHECK_STAMP):
	@mkdir -p $(TOOLS_BIN)
	curl -fsSL -o $(TOOLS_BIN)/shellcheck.tar.xz https://github.com/koalaman/shellcheck/releases/download/$(SHELLCHECK_VERSION)/shellcheck-$(SHELLCHECK_VERSION).linux.x86_64.tar.xz
	echo "$(SHELLCHECK_SHA256)  $(TOOLS_BIN)/shellcheck.tar.xz" | sha256sum -c --quiet
	tar -xJf $(TOOLS_BIN)/shellcheck.tar.xz -C $(TOOLS_BIN) --strip-components=1 shellcheck-$(SHELLCHECK_VERSION)/shellcheck
	@rm -f $(TOOLS_BIN)/shellcheck.tar.xz $(TOOLS_BIN)/.shellcheck-* && touch $@
