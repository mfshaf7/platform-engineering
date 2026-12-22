SHELL := /bin/bash
ANSIBLE_CONFIG := $(CURDIR)/ansible/ansible.cfg
ANSIBLE_TMP_DIR := /tmp/.ansible
ANSIBLE_EXTRA_VARS ?=
ANSIBLE_EXTRA_VARS_ARG := $(if $(strip $(ANSIBLE_EXTRA_VARS)),--extra-vars "$(ANSIBLE_EXTRA_VARS)",)
ANSIBLE_ENV := ANSIBLE_CONFIG=$(ANSIBLE_CONFIG) ANSIBLE_LOCAL_TEMP=$(ANSIBLE_TMP_DIR) ANSIBLE_REMOTE_TEMP=$(ANSIBLE_TMP_DIR)
AGENT_SOURCE_VAULT_ADDR ?= http://127.0.0.1:32200

.PHONY: help
help:
	@printf "Available targets:\n"
	@printf "  provision-wsl-host Run the WSL host provisioning playbook\n"
	@printf "  provision-k3s-node Run the k3s node provisioning playbook\n"
	@printf "  provision-transit-vault-host Run the dedicated transit Vault host provisioning playbook\n"
	@printf "  openproject-apply  Register and wait for the OpenProject Argo apps\n"
	@printf "  openproject-status Show current OpenProject Argo and workload status\n"
	@printf "  openproject-access Show the preferred Windows and WSL OpenProject URLs\n"
	@printf "  openproject-refresh-devint-access Refresh managed Windows localhost access for active OpenProject dev-integration profiles\n"
	@printf "  openproject-sync-admin-password Reconcile the admin password from Vault-backed secret into OpenProject\n"
	@printf "  openproject-configure-idea-backlog Remove demo projects and provision the workspace proposals backlog model\n"
	@printf "  openproject-configure-delivery-art Provision the workspace delivery ART project model\n"
	@printf "  openproject-sync-delivery-art-views Reconcile delivery boards, PM² initiative register, PI objectives, risk views, and Program Increment views\n"
	@printf "  openproject-check-delivery-art-quality Check the broker-projected Delivery ART quality posture\n"
	@printf "  openproject-standardize-delivery-art Normalize the live delivery ART records to the current field and narrative standard\n"
	@printf "  openproject-verify-clean-start Report production-activation hygiene and optionally enforce the stricter empty-plane gate\n"
	@printf "  openproject-provision-delivery-art-identities Create or converge assignable repo-owner identities for Workspace Delivery ART\n"
	@printf "  openproject-provision-operator-orchestration-identity Create or converge the OpenProject service identity for operator-orchestration-service\n"
	@printf "  openproject-provision-operator-orchestration-delivery-access Grant the broker service identity access to both proposal and delivery projects\n"
	@printf "  openproject-uninstall Remove the OpenProject Argo apps after GitOps removal\n"
	@printf "\nOpenProject delivery execution is broker-owned in operator-orchestration-service docs/operations/delivery-workflow-operator-surface.md\n"
	@printf "  devint-up Launch or converge a local dev-integration profile or runtime composition\n"
	@printf "  devint-status Show the current local dev-integration profile or runtime composition state\n"
	@printf "  devint-access Hold open the primary inspection surface for a local dev-integration profile\n"
	@printf "  devint-smoke Run profile smoke with active composition context when present\n"
	@printf "  devint-backup Capture an operator-local backup for a persistent profile that implements it\n"
	@printf "  devint-restore Restore an operator-local backup for a persistent profile that implements it\n"
	@printf "  devint-down Stop a local dev-integration profile or runtime composition while keeping product state\n"
	@printf "  devint-reset Tear down a local dev-integration profile and remove local state\n"
	@printf "  devint-promote-check Render the local handoff report required before governed stage rehearsal\n"
	@printf "  platform-drill Run the shared runtime-drill contract helper\n"
	@printf "  environment-readiness Assess aggregate governed readiness for stage or prod\n"
	@printf "  repository-provider-identity Validate, commission, deliver, or revoke the repository-custody GitHub App identity\n"
	@printf "  repository-provisioning-identity Validate, commission, deliver, or revoke the repository-provisioning GitHub App identity\n"
	@printf "  repository-lifecycle-identity Validate, commission, deliver, or revoke the repository-lifecycle GitHub App identity\n"
	@printf "  workspace-intake-identity Validate, commission, deliver, status-check, or revoke the Workspace operations Git identity\n"
	@printf "  prototype-landing-identity Validate, commission, deliver, suspend, or revoke the Prototype Landing Git identity\n"
	@printf "  prototype-maturity-identity Validate, commission, deliver, suspend, or revoke the Prototype Maturity Git identity\n"
	@printf "  prototype-closure-identity Validate, commission, deliver, suspend, or revoke the Prototype Closure Git identity\n"
	@printf "  proposal-target-identity Validate, commission, deliver, suspend, or revoke the Proposal Target Git identity\n"
	@printf "  prototype-closure-evidence Record bounded Platform-owned Closure runtime evidence\n"
	@printf "  agent-source-identity Validate, commission, deliver, suspend, or revoke the Agent source Git identity\n"
	@printf "  lifecycle-context Commission and prove the bounded OOS-to-CGG lifecycle context composition\n"
	@printf "  governance-console-session Validate, issue, inspect, or revoke the Console dev-integration session projection\n"
	@printf "  governance-console-runtime Observe or inspect the Console dev-integration runtime projection\n"
	@printf "  governance-console-cross-domain Activate or inspect Console cross-domain dev-integration\n"
	@printf "  governance-console-repository-catalog Commission the exact Repository-to-Catalog operating path\n"
	@printf "  governance-console-proposal-target Operate the exact Proposal Target loopback path\n"
	@printf "  governance-console-agent-console Validate or verify the governed Agent Console path\n"
	@printf "  model-profile-lifecycle Validate, project, apply, read back, or restore reviewed model-profile lifecycle source\n"
	@printf "  verify-platform-host Verify fresh WSL host and k3s bootstrap health\n"
	@printf "  verify-restart-survival Verify full restart survival across host, Vault, and core Argo apps\n"
	@printf "  openclaw-gateway-prepull-image Warm the current OpenClaw gateway image digest onto every node before rollout\n"
	@printf "  openclaw-gateway-tag Print the deterministic OpenClaw gateway release tag for an environment\n"
	@printf "  openclaw-gateway-pin Pin OpenClaw source SHAs for an environment from local repo checkouts\n"
	@printf "  openclaw-gateway-validate Validate an OpenClaw environment contract\n"
	@printf "  openclaw-gateway-record Record a built OpenClaw image digest into an environment contract\n"
	@printf "  openclaw-gateway-verification Record or validate OpenClaw stage verification evidence\n"
	@printf "  openclaw-gateway-promote Promote one validated OpenClaw environment candidate into another\n"
	@printf "  openclaw-gateway-prod-verification Record or validate post-promotion OpenClaw prod smoke evidence\n"
	@printf "  openclaw-gateway-readiness Manage the OpenClaw stage readiness decision\n"
	@printf "  openclaw-telegram-overlay-status Show the current Telegram overlay lane state\n"
	@printf "  openclaw-telegram-overlay-pin Pin a stage Telegram overlay source commit from local repos\n"
	@printf "  openclaw-telegram-overlay-validate Validate the Telegram overlay lane contract\n"
	@printf "  openclaw-telegram-overlay-record Record a built stage Telegram overlay image digest\n"
	@printf "  openclaw-telegram-overlay-disable Disable the Telegram overlay lane in stage\n"
	@printf "  openclaw-prod-state Set or inspect the OpenClaw prod lifecycle state\n"
	@printf "  openclaw-stage-state Resume, suspend, or inspect the OpenClaw stage environment\n"
	@printf "  render-windows-bootstrap Render the Windows WSL bootstrap script\n"
	@printf "  validate           Run repo validation checks\n"
	@printf "  show-prod-versions Show current prod version pins\n"
	@printf "  show-stage-versions Show current stage version pins\n"
	@printf "\n"
	@printf "Legacy migration helpers (historical Docker-to-Platform-Core cutover only):\n"
	@printf "  legacy-capture-cutover-evidence Snapshot legacy cutover host and runtime state\n"
	@printf "  legacy-render-cutover-command-inventory Render historical stop/start command inventory\n"
	@printf "  legacy-render-cutover-record Render the historical cutover record template\n"
	@printf "  legacy-render-runtime-container-verification Render historical runtime container verification commands\n"
	@printf "  legacy-render-runtime-reachability Render historical runtime reachability checklist\n"
	@printf "  legacy-render-windows-cutover-inventory Render historical Windows task cutover inventory\n"
	@printf "  legacy-capture-windows-task-evidence Capture historical Windows scheduled-task evidence\n"
	@printf "\n"
	@printf "Override variables with ANSIBLE_EXTRA_VARS, for example:\n"
	@printf "  make render-windows-bootstrap ANSIBLE_EXTRA_VARS=\"platform_windows_wsl_distro=Platform-Core\"\n"

.PHONY: provision-wsl-host
provision-wsl-host:
	$(ANSIBLE_ENV) ansible-playbook -i ansible/inventory/hosts.ini ansible/playbooks/provision-wsl-host.yml $(ANSIBLE_EXTRA_VARS_ARG)

.PHONY: provision-k3s-node
provision-k3s-node:
	$(ANSIBLE_ENV) ansible-playbook -i ansible/inventory/hosts.ini ansible/playbooks/provision-k3s-node.yml $(ANSIBLE_EXTRA_VARS_ARG)

.PHONY: provision-transit-vault-host
provision-transit-vault-host:
	$(ANSIBLE_ENV) ansible-playbook -i ansible/inventory/hosts.ini ansible/playbooks/provision-transit-vault-host.yml $(ANSIBLE_EXTRA_VARS_ARG)

.PHONY: legacy-capture-cutover-evidence
legacy-capture-cutover-evidence:
	$(ANSIBLE_ENV) ansible-playbook -i ansible/inventory/hosts.ini ansible/playbooks/legacy/capture-cutover-evidence.yml $(ANSIBLE_EXTRA_VARS_ARG)

.PHONY: legacy-render-cutover-command-inventory
legacy-render-cutover-command-inventory:
	$(ANSIBLE_ENV) ansible-playbook ansible/playbooks/legacy/render-cutover-command-inventory.yml $(ANSIBLE_EXTRA_VARS_ARG)

.PHONY: legacy-render-cutover-record
legacy-render-cutover-record:
	$(ANSIBLE_ENV) ansible-playbook ansible/playbooks/legacy/render-cutover-record.yml $(ANSIBLE_EXTRA_VARS_ARG)

.PHONY: legacy-render-runtime-container-verification
legacy-render-runtime-container-verification:
	$(ANSIBLE_ENV) ansible-playbook ansible/playbooks/legacy/render-runtime-container-verification.yml $(ANSIBLE_EXTRA_VARS_ARG)

.PHONY: legacy-render-runtime-reachability
legacy-render-runtime-reachability:
	$(ANSIBLE_ENV) ansible-playbook ansible/playbooks/legacy/render-runtime-reachability-checklist.yml $(ANSIBLE_EXTRA_VARS_ARG)

.PHONY: legacy-render-windows-cutover-inventory
legacy-render-windows-cutover-inventory:
	$(ANSIBLE_ENV) ansible-playbook ansible/playbooks/legacy/render-windows-cutover-inventory.yml $(ANSIBLE_EXTRA_VARS_ARG)

.PHONY: legacy-capture-windows-task-evidence
legacy-capture-windows-task-evidence:
	$(ANSIBLE_ENV) ansible-playbook ansible/playbooks/legacy/capture-windows-task-evidence.yml $(ANSIBLE_EXTRA_VARS_ARG)

.PHONY: openproject-apply
openproject-apply:
	./products/openproject/scripts/openproject_apply.sh

.PHONY: openproject-status
openproject-status:
	./products/openproject/scripts/openproject_status.sh

.PHONY: openproject-access
openproject-access:
	./products/openproject/scripts/openproject_access.sh

.PHONY: openproject-refresh-devint-access
openproject-refresh-devint-access: render-windows-bootstrap
	./products/openproject/scripts/openproject_refresh_devint_access.sh

.PHONY: openproject-sync-admin-password
openproject-sync-admin-password:
	./products/openproject/scripts/openproject_sync_admin_password.sh

.PHONY: openproject-configure-idea-backlog
openproject-configure-idea-backlog:
	./products/openproject/scripts/openproject_configure_idea_backlog.sh

.PHONY: openproject-configure-delivery-art
openproject-configure-delivery-art:
	OPENPROJECT_DELIVERY_PI_NAMES="$(PI_NAMES)" ./products/openproject/scripts/openproject_configure_delivery_art.sh

.PHONY: openproject-sync-delivery-art-views
openproject-sync-delivery-art-views:
	OPENPROJECT_DELIVERY_PI_NAMES="$(PI_NAMES)" ./products/openproject/scripts/openproject_sync_delivery_art_views.sh

.PHONY: openproject-check-delivery-art-quality
openproject-check-delivery-art-quality:
	TARGET_EPIC_ID="$(TARGET_EPIC_ID)" BROKER_NAMESPACE="$(BROKER_NAMESPACE)" BROKER_DEPLOYMENT="$(BROKER_DEPLOYMENT)" BROKER_PORT="$(BROKER_PORT)" OPENPROJECT_NAMESPACE="$(OPENPROJECT_NAMESPACE)" \
		./products/openproject/scripts/openproject_check_delivery_art_quality.sh

.PHONY: openproject-standardize-delivery-art
openproject-standardize-delivery-art:
	TARGET_EPIC_ID="$(TARGET_EPIC_ID)" OPENPROJECT_NAMESPACE="$(OPENPROJECT_NAMESPACE)" OPENPROJECT_DEPLOYMENT="$(OPENPROJECT_DEPLOYMENT)" OPENPROJECT_DELIVERY_PROJECT_IDENTIFIER="$(OPENPROJECT_DELIVERY_PROJECT_IDENTIFIER)" \
	./products/openproject/scripts/openproject_standardize_delivery_art.sh

.PHONY: openproject-verify-clean-start
openproject-verify-clean-start:
	REQUIRE_EMPTY="$(REQUIRE_EMPTY)" ./products/openproject/scripts/openproject_verify_clean_start.sh

.PHONY: openproject-provision-delivery-art-identities
openproject-provision-delivery-art-identities:
	./products/openproject/scripts/openproject_provision_delivery_art_identities.sh

.PHONY: openproject-provision-operator-orchestration-identity
openproject-provision-operator-orchestration-identity:
	./products/openproject/scripts/openproject_provision_operator_orchestration_identity.sh

.PHONY: openproject-provision-operator-orchestration-delivery-access
openproject-provision-operator-orchestration-delivery-access:
	OPENPROJECT_AUTOMATION_PROJECT_IDENTIFIERS_JSON='["workspace-proposals","workspace-delivery-art"]' \
	./products/openproject/scripts/openproject_provision_operator_orchestration_identity.sh

.PHONY: openproject-uninstall
openproject-uninstall:
	./products/openproject/scripts/openproject_uninstall.sh

.PHONY: devint-up
devint-up:
	@test -n "$(PROFILE)$(COMPOSITION)" || { echo "PROFILE or COMPOSITION is required"; exit 1; }
	@test -z "$(PROFILE)" -o -z "$(COMPOSITION)" || { echo "PROFILE and COMPOSITION are mutually exclusive"; exit 1; }
	@if [ -f "$$HOME/.local/state/platform-core-recovery/automatic/runner.py" ]; then /usr/bin/python3 -I "$$HOME/.local/state/platform-core-recovery/automatic/runner.py" before-deploy; fi
	python3 scripts/dev_integration.py up $(if $(COMPOSITION),--composition $(COMPOSITION),--profile $(PROFILE)) $(if $(OPERATOR),--operator $(OPERATOR),) $(if $(EXTRA_ARGS),$(EXTRA_ARGS),)
	@if [ -f "$$HOME/.local/state/platform-core-recovery/automatic/runner.py" ]; then /usr/bin/python3 -I "$$HOME/.local/state/platform-core-recovery/automatic/runner.py" after-deploy; fi

.PHONY: governance-console-session
governance-console-session:
	@test -n "$(ACTION)" || { echo "ACTION is required: validate, issue, inspect, or revoke"; exit 1; }
	python3 products/governance-operations-console/scripts/console_session_projection.py $(ACTION) $(if $(ARGS),$(ARGS),)

.PHONY: governance-console-runtime
governance-console-runtime:
	@test -n "$(ACTION)" || { echo "ACTION is required: validate, project, inspect, project-product-health, or inspect-product-health"; exit 1; }
	python3 products/governance-operations-console/scripts/console_runtime_observations.py $(ACTION) $(if $(ARGS),$(ARGS),)

.PHONY: governance-console-cross-domain
governance-console-cross-domain:
	@test -n "$(ACTION)" || { echo "ACTION is required: validate, activate, status, restart, rehearse, catalog-rehearse, commission, rollback, or cleanup"; exit 1; }
	python3 products/governance-operations-console/scripts/console_cross_domain_activation.py $(ACTION) $(if $(ARGS),$(ARGS),)

.PHONY: governance-console-repository-catalog
governance-console-repository-catalog:
	@test -n "$(ACTION)" || { echo "ACTION is required: validate, activate, status, restart, catalog-rehearse, commission, rollback, or cleanup"; exit 1; }
	python3 products/governance-operations-console/scripts/console_cross_domain_activation.py --policy products/governance-operations-console/repository-catalog-commissioning-policy.yaml $(ACTION) $(if $(ARGS),$(ARGS),)

.PHONY: governance-console-proposal-target
governance-console-proposal-target:
	@test -n "$(ACTION)" || { echo "ACTION is required: validate, activate, status, restart, rehearse, proposal-target-commission, verify-proposal-target-commissioning, rollback, or cleanup"; exit 1; }
	python3 products/governance-operations-console/scripts/console_cross_domain_activation.py --policy products/governance-operations-console/proposal-target-commissioning-policy.yaml $(ACTION) $(if $(ARGS),$(ARGS),)

.PHONY: governance-console-agent-console
governance-console-agent-console:
	@test -n "$(ACTION)" || { echo "ACTION is required: validate or verify-operating"; exit 1; }
	python3 products/governance-operations-console/scripts/agent_console_platform.py $(ACTION) $(if $(ARGS),$(ARGS),)

.PHONY: governance-console-product-publication
governance-console-product-publication:
	@test -n "$(ACTION)" || { echo "ACTION is required: validate, activate, status, commission, verify-operating, or rollback"; exit 1; }
	python3 products/governance-operations-console/scripts/product_publication_platform.py $(ACTION) $(if $(ARGS),$(ARGS),)

.PHONY: governance-console-complete-runtime
governance-console-complete-runtime:
	@test -n "$(ACTION)" || { echo "ACTION is required: validate, activate, status, restart, rollback, cleanup, teardown, verify-operating, or renew-session"; exit 1; }
	@if [ -f "$$HOME/.local/state/platform-core-recovery/automatic/runner.py" ] && [ "$(ACTION)" = activate ]; then /usr/bin/python3 -I "$$HOME/.local/state/platform-core-recovery/automatic/runner.py" before-deploy; fi
	python3 products/governance-operations-console/scripts/console_complete_runtime.py $(ACTION) $(if $(ARGS),$(ARGS),)
	@if [ -f "$$HOME/.local/state/platform-core-recovery/automatic/runner.py" ] && [ "$(ACTION)" = activate ]; then /usr/bin/python3 -I "$$HOME/.local/state/platform-core-recovery/automatic/runner.py" after-deploy; fi

.PHONY: governance-console-release-identity
governance-console-release-identity:
	@test -n "$(ACTION)" || { echo "ACTION is required: validate, status, commission, refresh, or revoke"; exit 1; }
	python3 products/governance-operations-console/scripts/console_release_identity.py $(ACTION) --policy products/governance-operations-console/complete-runtime-policy.yaml $(if $(ARGS),$(ARGS),)

.PHONY: devint-status
devint-status:
	@test -n "$(PROFILE)$(COMPOSITION)" || { echo "PROFILE or COMPOSITION is required"; exit 1; }
	@test -z "$(PROFILE)" -o -z "$(COMPOSITION)" || { echo "PROFILE and COMPOSITION are mutually exclusive"; exit 1; }
	python3 scripts/dev_integration.py status $(if $(COMPOSITION),--composition $(COMPOSITION),--profile $(PROFILE)) $(if $(OPERATOR),--operator $(OPERATOR),) $(if $(EXTRA_ARGS),$(EXTRA_ARGS),)

.PHONY: devint-access
devint-access:
	@test -n "$(PROFILE)" || { echo "PROFILE is required, for example: make devint-access PROFILE=accepted-idea-delivery"; exit 1; }
	python3 scripts/dev_integration.py access --profile $(PROFILE) $(if $(OPERATOR),--operator $(OPERATOR),) $(if $(EXTRA_ARGS),$(EXTRA_ARGS),)

.PHONY: devint-smoke
devint-smoke:
	@test -n "$(PROFILE)" || { echo "PROFILE is required, for example: make devint-smoke PROFILE=idea-workflow"; exit 1; }
	python3 scripts/dev_integration.py smoke --profile $(PROFILE) $(if $(COMPOSITION_CONTEXT),--composition-context $(COMPOSITION_CONTEXT),) $(if $(OPERATOR),--operator $(OPERATOR),) $(if $(EXTRA_ARGS),$(EXTRA_ARGS),)

.PHONY: devint-backup
devint-backup:
	@test -n "$(PROFILE)" || { echo "PROFILE is required, for example: make devint-backup PROFILE=temporal"; exit 1; }
	DEVINT_BACKUP_FILE="$(BACKUP_FILE)" python3 scripts/dev_integration.py backup --profile $(PROFILE) $(if $(OPERATOR),--operator $(OPERATOR),) $(if $(EXTRA_ARGS),$(EXTRA_ARGS),)

.PHONY: devint-restore
devint-restore:
	@test -n "$(PROFILE)" || { echo "PROFILE is required, for example: make devint-restore PROFILE=temporal BACKUP_FILE=/path/to/backup.sql CONFIRM=restore-temporal"; exit 1; }
	@test -n "$(BACKUP_FILE)" || { echo "BACKUP_FILE is required"; exit 1; }
	@if [ -f "$$HOME/.local/state/platform-core-recovery/automatic/runner.py" ]; then /usr/bin/python3 -I "$$HOME/.local/state/platform-core-recovery/automatic/runner.py" before-deploy; fi
	DEVINT_BACKUP_FILE="$(BACKUP_FILE)" CONFIRM="$(CONFIRM)" python3 scripts/dev_integration.py restore --profile $(PROFILE) $(if $(OPERATOR),--operator $(OPERATOR),) $(if $(EXTRA_ARGS),$(EXTRA_ARGS),)
	@if [ -f "$$HOME/.local/state/platform-core-recovery/automatic/runner.py" ]; then /usr/bin/python3 -I "$$HOME/.local/state/platform-core-recovery/automatic/runner.py" after-deploy; fi

.PHONY: devint-down
devint-down:
	@test -n "$(PROFILE)$(COMPOSITION)" || { echo "PROFILE or COMPOSITION is required"; exit 1; }
	@test -z "$(PROFILE)" -o -z "$(COMPOSITION)" || { echo "PROFILE and COMPOSITION are mutually exclusive"; exit 1; }
	python3 scripts/dev_integration.py down $(if $(COMPOSITION),--composition $(COMPOSITION),--profile $(PROFILE)) $(if $(OPERATOR),--operator $(OPERATOR),) $(if $(EXTRA_ARGS),$(EXTRA_ARGS),)

.PHONY: devint-reset
devint-reset:
	@test -n "$(PROFILE)" || { echo "PROFILE is required, for example: make devint-reset PROFILE=idea-workflow"; exit 1; }
	@if [ -f "$$HOME/.local/state/platform-core-recovery/automatic/runner.py" ]; then /usr/bin/python3 -I "$$HOME/.local/state/platform-core-recovery/automatic/runner.py" before-deploy; fi
	CONFIRM="$(CONFIRM)" python3 scripts/dev_integration.py reset --profile $(PROFILE) $(if $(OPERATOR),--operator $(OPERATOR),) $(if $(EXTRA_ARGS),$(EXTRA_ARGS),)
	@if [ -f "$$HOME/.local/state/platform-core-recovery/automatic/runner.py" ]; then /usr/bin/python3 -I "$$HOME/.local/state/platform-core-recovery/automatic/runner.py" after-deploy; fi

.PHONY: devint-promote-check
devint-promote-check:
	@test -n "$(PROFILE)" || { echo "PROFILE is required, for example: make devint-promote-check PROFILE=idea-workflow"; exit 1; }
	python3 scripts/dev_integration.py promote-check --profile $(PROFILE) $(if $(OPERATOR),--operator $(OPERATOR),) $(if $(EXTRA_ARGS),$(EXTRA_ARGS),)

.PHONY: platform-drill
platform-drill:
	@test -n "$(ACTION)" || { echo "ACTION is required, for example: make platform-drill ACTION=plan PROFILE=active-stack-runtime-drill"; exit 1; }
	python3 scripts/platform_drill.py $(ACTION) $(if $(PROFILE),--profile $(PROFILE),) $(if $(PROFILE_PATH),--profile-path $(PROFILE_PATH),) $(if $(RUN),--run $(RUN),) $(if $(OPERATOR),--operator $(OPERATOR),) $(if $(ACTOR),--actor $(ACTOR),) $(if $(CHECK),--check $(CHECK),) $(if $(STATUS),--status $(STATUS),) $(if $(PHASE),--phase $(PHASE),) $(if $(SURFACE),--surface $(SURFACE),) $(if $(RUN_ID),--run-id $(RUN_ID),) $(if $(NOTE),--note "$(NOTE)",) $(if $(AUTHORIZATION_REF),--authorization-ref "$(AUTHORIZATION_REF)",) $(if $(AUTHORIZATION_DIGEST),--authorization-digest $(AUTHORIZATION_DIGEST),) $(if $(AUTHORIZATION_FILE),--authorization-file "$(AUTHORIZATION_FILE)",) $(if $(OPERATOR_APPROVAL_FILE),--operator-approval-file "$(OPERATOR_APPROVAL_FILE)",) $(if $(SECURITY_AUTHORIZATION_FILE),--security-authorization-file "$(SECURITY_AUTHORIZATION_FILE)",) $(if $(BASELINE_FILE),--baseline-file "$(BASELINE_FILE)",) $(if $(BASELINE_EVIDENCE_ROOT),--baseline-evidence-root "$(BASELINE_EVIDENCE_ROOT)",) $(if $(EVIDENCE_REF),--evidence-ref "$(EVIDENCE_REF)",) $(if $(DECISION),--decision $(DECISION),) $(if $(JUSTIFICATION),--justification "$(JUSTIFICATION)",) $(if $(OWNER),--owner "$(OWNER)",) $(if $(REVIEW_ON),--review-on "$(REVIEW_ON)",) $(if $(OUTPUT_ROOT),--output-root $(OUTPUT_ROOT),) $(if $(FORMAT),--format $(FORMAT),)

.PHONY: environment-readiness
environment-readiness:
	@test -n "$(ACTION)" || { echo "ACTION is required, for example: make environment-readiness ACTION=validate ENVIRONMENT=stage"; exit 1; }
	@test -n "$(ENVIRONMENT)" || { echo "ENVIRONMENT is required, for example: make environment-readiness ACTION=validate ENVIRONMENT=stage"; exit 1; }
	python3 scripts/validate_environment_readiness.py $(ACTION) $(ENVIRONMENT)

.PHONY: workspace-intake-identity
workspace-intake-identity:
	@test -n "$(ACTION)" || { echo "ACTION is required: validate, commission, deliver, status, or revoke"; exit 1; }
	python3 scripts/workspace_intake_identity.py $(ACTION) $(ARGS)

.PHONY: prototype-landing-identity
prototype-landing-identity:
	@test -n "$(ACTION)" || { echo "ACTION is required: validate, commission, deliver, suspend, or revoke"; exit 1; }
	python3 scripts/prototype_landing_identity.py $(ACTION) $(ARGS)

.PHONY: prototype-maturity-identity
prototype-maturity-identity:
	@test -n "$(ACTION)" || { echo "ACTION is required: validate, commission, deliver, suspend, or revoke"; exit 1; }
	python3 scripts/prototype_maturity_identity.py $(ACTION) $(ARGS)

.PHONY: prototype-closure-identity
prototype-closure-identity:
	@test -n "$(ACTION)" || { echo "ACTION is required: validate, commission, deliver, suspend, or revoke"; exit 1; }
	python3 scripts/prototype_closure_identity.py $(ACTION) $(ARGS)

.PHONY: proposal-target-identity
proposal-target-identity:
	@test -n "$(ACTION)" || { echo "ACTION is required: validate, commission, deliver, suspend, or revoke"; exit 1; }
	python3 products/governance-operations-console/scripts/proposal_target_identity.py $(ACTION) $(ARGS)

.PHONY: prototype-closure-evidence
prototype-closure-evidence:
	@test -n "$(ACTION)" || { echo "ACTION is required: record-owner-evidence or record-post-merge-disposition"; exit 1; }
	@test -n "$(EVIDENCE_FILE)" || { echo "EVIDENCE_FILE is required"; exit 1; }
	python3 scripts/prototype_closure_evidence.py --evidence-file "$(EVIDENCE_FILE)" $(ACTION) $(ARGS)

.PHONY: agent-source-identity
agent-source-identity:
	@test -n "$(ACTION)" || { echo "ACTION is required: validate, commission, deliver, suspend, or revoke"; exit 1; }
	VAULT_ADDR="$(AGENT_SOURCE_VAULT_ADDR)" python3 scripts/agent_source_identity.py $(ACTION) $(ARGS)

.PHONY: lifecycle-context
lifecycle-context:
	@test -n "$(ACTION)" || { echo "ACTION is required: validate, up, status, smoke, suspend, down, or rollback"; exit 1; }
	python3 dev-integration/compositions/lifecycle-context/lifecycle.py $(ACTION) $(if $(OPERATOR),--operator $(OPERATOR),) $(ARGS)

.PHONY: repository-provider-identity
repository-provider-identity:
	@test -n "$(ACTION)" || { echo "ACTION is required: validate, commission, deliver, or revoke"; exit 1; }
	python3 scripts/repository_provider_identity.py $(ACTION) $(ARGS)

.PHONY: repository-provisioning-identity
repository-provisioning-identity:
	@test -n "$(ACTION)" || { echo "ACTION is required: validate, commission, deliver, or revoke"; exit 1; }
	python3 scripts/repository_provisioning_identity.py $(ACTION) $(ARGS)

.PHONY: repository-lifecycle-identity
repository-lifecycle-identity:
	@test -n "$(ACTION)" || { echo "ACTION is required: validate, commission, deliver, or revoke"; exit 1; }
	python3 scripts/repository_lifecycle_identity.py $(ACTION) $(ARGS)

.PHONY: verify-platform-host
verify-platform-host:
	$(ANSIBLE_ENV) ansible-playbook -i ansible/inventory/hosts.ini ansible/playbooks/verify-platform-host.yml $(ANSIBLE_EXTRA_VARS_ARG)

.PHONY: verify-restart-survival
verify-restart-survival: verify-platform-host

.PHONY: openclaw-gateway-prepull-image
openclaw-gateway-prepull-image:
	@test -n "$(ENVIRONMENT)" || { echo "ENVIRONMENT is required, for example: make openclaw-gateway-prepull-image ENVIRONMENT=stage"; exit 1; }
	python3 products/openclaw/scripts/prepull_gateway_image.py $(ENVIRONMENT)

.PHONY: openclaw-gateway-tag
openclaw-gateway-tag:
	@test -n "$(ENVIRONMENT)" || { echo "ENVIRONMENT is required, for example: make openclaw-gateway-tag ENVIRONMENT=stage"; exit 1; }
	python3 products/openclaw/scripts/gateway_release.py tag $(ENVIRONMENT)

.PHONY: openclaw-gateway-pin
openclaw-gateway-pin:
	@test -n "$(ENVIRONMENT)" || { echo "ENVIRONMENT is required, for example: make openclaw-gateway-pin ENVIRONMENT=stage"; exit 1; }
	python3 products/openclaw/scripts/gateway_release.py pin $(ENVIRONMENT)

.PHONY: openclaw-gateway-validate
openclaw-gateway-validate:
	@test -n "$(ENVIRONMENT)" || { echo "ENVIRONMENT is required, for example: make openclaw-gateway-validate ENVIRONMENT=stage"; exit 1; }
	python3 products/openclaw/scripts/gateway_release.py validate $(ENVIRONMENT) $(if $(REQUIRE_DETERMINISTIC_TAG),--require-deterministic-tag,)

.PHONY: openclaw-gateway-record
openclaw-gateway-record:
	@test -n "$(ENVIRONMENT)" || { echo "ENVIRONMENT is required, for example: make openclaw-gateway-record ENVIRONMENT=stage DIGEST=sha256:..."; exit 1; }
	@test -n "$(DIGEST)" || { echo "DIGEST is required, for example: make openclaw-gateway-record ENVIRONMENT=stage DIGEST=sha256:..."; exit 1; }
	python3 products/openclaw/scripts/gateway_release.py record $(ENVIRONMENT) --digest $(DIGEST) $(if $(TAG),--tag $(TAG),) $(if $(PLATFORM_SHA),--platform-sha $(PLATFORM_SHA),)

.PHONY: openclaw-gateway-verification
openclaw-gateway-verification:
	@test -n "$(ACTION)" || { echo "ACTION is required, for example: make openclaw-gateway-verification ACTION=validate"; exit 1; }
	python3 products/openclaw/scripts/gateway_release.py verification $(ACTION) $(if $(STATUS),--status $(STATUS),) $(if $(NOTE),--note "$(NOTE)",) $(if $(VERIFIED_BY),--verified-by $(VERIFIED_BY),) $(if $(EVIDENCE_REF),--evidence-ref "$(EVIDENCE_REF)",) $(if $(CHECK_RESULTS),--check-results "$(CHECK_RESULTS)",)

.PHONY: openclaw-gateway-promote
openclaw-gateway-promote:
	@test -n "$(SOURCE_ENVIRONMENT)" || { echo "SOURCE_ENVIRONMENT is required, for example: make openclaw-gateway-promote SOURCE_ENVIRONMENT=stage TARGET_ENVIRONMENT=prod"; exit 1; }
	@test -n "$(TARGET_ENVIRONMENT)" || { echo "TARGET_ENVIRONMENT is required, for example: make openclaw-gateway-promote SOURCE_ENVIRONMENT=stage TARGET_ENVIRONMENT=prod"; exit 1; }
	python3 products/openclaw/scripts/gateway_release.py promote $(SOURCE_ENVIRONMENT) $(TARGET_ENVIRONMENT)

.PHONY: openclaw-gateway-prod-verification
openclaw-gateway-prod-verification:
	@test -n "$(ACTION)" || { echo "ACTION is required, for example: make openclaw-gateway-prod-verification ACTION=validate"; exit 1; }
	python3 products/openclaw/scripts/gateway_release.py prod-verification $(ACTION) $(if $(STATUS),--status $(STATUS),) $(if $(NOTE),--note "$(NOTE)",) $(if $(VERIFIED_BY),--verified-by $(VERIFIED_BY),) $(if $(EVIDENCE_REF),--evidence-ref "$(EVIDENCE_REF)",) $(if $(CHECK_RESULTS),--check-results "$(CHECK_RESULTS)",)

.PHONY: openclaw-gateway-readiness
openclaw-gateway-readiness:
	@test -n "$(ACTION)" || { echo "ACTION is required, for example: make openclaw-gateway-readiness ACTION=validate"; exit 1; }
	python3 products/openclaw/scripts/gateway_release.py readiness $(ACTION) $(if $(STATUS),--status $(STATUS),) $(if $(NOTE),--note "$(NOTE)",) $(if $(APPROVED_BY),--approved-by $(APPROVED_BY),)

.PHONY: openclaw-telegram-overlay-status
openclaw-telegram-overlay-status:
	python3 products/openclaw/scripts/telegram_overlay_experiment.py status stage

.PHONY: openclaw-telegram-overlay-pin
openclaw-telegram-overlay-pin:
	python3 products/openclaw/scripts/telegram_overlay_experiment.py pin stage $(if $(TELEGRAM_REPO),--telegram-repo $(TELEGRAM_REPO),) $(if $(TELEGRAM_REF),--telegram-ref $(TELEGRAM_REF),)

.PHONY: openclaw-telegram-overlay-validate
openclaw-telegram-overlay-validate:
	python3 products/openclaw/scripts/telegram_overlay_experiment.py validate stage

.PHONY: openclaw-telegram-overlay-record
openclaw-telegram-overlay-record:
	@test -n "$(DIGEST)" || { echo "DIGEST is required, for example: make openclaw-telegram-overlay-record DIGEST=sha256:..."; exit 1; }
	python3 products/openclaw/scripts/telegram_overlay_experiment.py record stage --digest $(DIGEST) $(if $(TAG),--tag $(TAG),) $(if $(PLATFORM_SHA),--platform-sha $(PLATFORM_SHA),)

.PHONY: openclaw-telegram-overlay-disable
openclaw-telegram-overlay-disable:
	python3 products/openclaw/scripts/telegram_overlay_experiment.py disable stage $(if $(NOTE),--note "$(NOTE)",)

.PHONY: openclaw-prod-state
openclaw-prod-state:
	@test -n "$(STATE)" || { echo "STATE is required, for example: make openclaw-prod-state STATE=suspended CHANGED_BY=mfshaf7 REASON=incident-containment"; exit 1; }
	python3 products/openclaw/scripts/set_prod_environment_state.py $(STATE) $(if $(CHANGED_BY),--changed-by $(CHANGED_BY),) $(if $(REASON),--reason "$(REASON)",) $(if $(INCIDENT_REF),--incident-ref "$(INCIDENT_REF)",) $(if $(NOTE),--note "$(NOTE)",)

.PHONY: openclaw-stage-state
openclaw-stage-state:
	@test -n "$(STATE)" || { echo "STATE is required, for example: make openclaw-stage-state STATE=resume COMPONENTS=gateway,version"; exit 1; }
	python3 products/openclaw/scripts/set_stage_environment_state.py $(STATE) $(if $(COMPONENTS),--components $(COMPONENTS),)

.PHONY: render-windows-bootstrap
render-windows-bootstrap:
	$(ANSIBLE_ENV) ansible-playbook ansible/playbooks/render-windows-bootstrap.yml $(ANSIBLE_EXTRA_VARS_ARG)

OOS_REPO_ROOT ?= ../operator-orchestration-service

.PHONY: model-profile-lifecycle
model-profile-lifecycle:
	python3 scripts/model_profile_lifecycle.py --oos-repo-root "$(OOS_REPO_ROOT)" $(ACTION) $(ARGS)

.PHONY: validate
validate:
	python3 scripts/validate_repo_structure.py
	python3 products/governance-operations-console/scripts/console_session_projection.py validate
	python3 products/governance-operations-console/scripts/test_console_session_projection.py
	python3 products/governance-operations-console/scripts/console_runtime_observations.py validate
	python3 products/governance-operations-console/scripts/test_console_frontend_artifact.py
	python3 scripts/test_wsl_memory.py
	python3 scripts/test_dev_storage.py
	python3 scripts/test_local_recovery.py
	python3 scripts/test_platform_checkpoint.py
	python3 products/governance-operations-console/scripts/test_console_artifact_recovery.py
	python3 scripts/test_runtime_artifact_integrity.py
	python3 scripts/test_runtime_image_archives.py
	python3 products/governance-operations-console/scripts/proposal_target_identity.py validate
	python3 products/governance-operations-console/scripts/test_proposal_target_identity.py
	python3 products/governance-operations-console/scripts/agent_console_platform.py validate
	python3 products/governance-operations-console/scripts/test_agent_console_platform.py
	python3 products/governance-operations-console/scripts/test_product_publication_platform.py
	python3 products/governance-operations-console/scripts/console_complete_runtime.py validate
	python3 products/governance-operations-console/scripts/test_platform_operation_provider.py
	python3 products/governance-operations-console/scripts/test_console_project_runtime_setup.py
	python3 products/governance-operations-console/scripts/test_console_project_runtime_snapshot.py
	python3 products/governance-operations-console/scripts/test_console_project_runtime_lifecycle.py
	python3 products/governance-operations-console/scripts/test_console_project_runtime_evidence.py
	python3 products/governance-operations-console/scripts/test_console_dev_integration_profiles.py
	python3 products/governance-operations-console/scripts/test_console_governed_products.py
	python3 products/governance-operations-console/scripts/console_release_identity.py validate --policy products/governance-operations-console/complete-runtime-policy.yaml
	python3 products/governance-operations-console/scripts/test_console_release_dispatch.py
	python3 products/governance-operations-console/scripts/test_console_release_source.py
	python3 products/governance-operations-console/scripts/test_prototype_closure_disposition.py
	python3 products/governance-operations-console/scripts/test_console_record_authority.py
	python3 products/governance-operations-console/scripts/test_console_repository_reader.py
	python3 products/governance-operations-console/scripts/test_console_repository_connections.py
	cd products/governance-operations-console/scripts && PYTHONPATH="$(CURDIR)/scripts" python3 -m unittest \
		test_console_instance_records test_console_instance_source test_console_private_source \
		test_console_private_checkout test_console_component_diagnostics test_console_startup_log
	python3 scripts/repository_provider_identity.py validate
	python3 scripts/test_repository_provider_identity.py
	python3 scripts/test_repository_provider_account.py
	python3 scripts/repository_provisioning_identity.py validate
	python3 scripts/test_repository_provisioning_identity.py
	python3 scripts/repository_lifecycle_identity.py validate
	python3 scripts/test_repository_lifecycle_identity.py
	python3 scripts/workspace_intake_identity.py validate
	python3 scripts/test_workspace_intake_identity.py
	python3 scripts/prototype_landing_identity.py validate
	python3 scripts/test_prototype_landing_identity.py
	python3 scripts/prototype_maturity_identity.py validate
	python3 scripts/test_prototype_maturity_identity.py
	python3 scripts/prototype_closure_identity.py validate
	python3 scripts/test_prototype_closure_identity.py
	python3 scripts/test_prototype_closure_evidence.py
	python3 scripts/agent_source_identity.py validate
	python3 scripts/test_agent_source_identity.py
	# The admitted suite includes agent intent, checkpoint, routing, provider and Console runtime tests.
	OOS_REPO_ROOT="$(abspath $(OOS_REPO_ROOT))" python3 scripts/test_dev_integration.py
	# Composition tests already collect CompositionPreflightTests.
	python3 scripts/test_dev_integration_compositions.py
	python3 dev-integration/compositions/lifecycle-context/test_lifecycle.py
	python3 scripts/test_dev_integration_auto_resume.py
	python3 products/openproject/catalog-control/test_validate_catalog_control.py
	python3 scripts/test_dev_integration_host_services.py
	python3 scripts/validate_governance_docs.py
	python3 scripts/validate_ai_model_profiles.py
	python3 scripts/test_ai_model_profiles.py
	python3 scripts/model_profile_lifecycle.py --oos-repo-root "$(OOS_REPO_ROOT)" validate
	OOS_REPO_ROOT="$(OOS_REPO_ROOT)" python3 scripts/test_model_profile_lifecycle.py
	OOS_REPO_ROOT="$(OOS_REPO_ROOT)" python3 products/governance-operations-console/scripts/test_console_model_profiles.py
	python3 scripts/test_profile_request_setup.py
	python3 scripts/test_governed_ai_gateway_policy.py
	python3 scripts/test_governed_ai_gateway_runtime.py
	python3 scripts/test_native_advisor_schema.py
	python3 scripts/test_governed_ai_ollama_adapter.py
	python3 scripts/validate_operational_docs.py
	python3 products/openproject/scripts/validate_delivery_art_blocker_workflow_projection.py --repo-root . --oos-repo-root "$(OOS_REPO_ROOT)"
	python3 products/openproject/scripts/test_validate_delivery_art_blocker_workflow_projection.py
	python3 products/openproject/scripts/test_openproject_check_delivery_art_quality.py
	python3 products/openproject/scripts/test_openproject_platform_admin_adapter.py
	python3 products/openproject/scripts/test_validate_openproject_platform_admin_surface.py
	python3 scripts/validate_environment_readiness.py status stage
	python3 scripts/validate_environment_readiness.py status prod
	python3 scripts/validate_single_host_scaling.py
	python3 scripts/validate_observability_taxonomy.py --check-routes
	bash dev-integration/profiles/temporal/scripts/validate_chart.sh
	python3 dev-integration/profiles/temporal/scripts/test_controlled_proof.py
	helm lint charts/openclaw-gateway
	helm lint charts/platform-version
	terraform -chdir=terraform/environments/prod fmt -check
	terraform -chdir=terraform/environments/prod init -backend=false
	terraform -chdir=terraform/environments/prod validate

.PHONY: show-prod-versions
show-prod-versions:
	cat environments/prod/versions.yaml

.PHONY: show-stage-versions
show-stage-versions:
	cat environments/stage/versions.yaml
