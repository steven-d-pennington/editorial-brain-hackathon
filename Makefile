# The Editorial Brain — build and deployment review (ADR-001: plain CloudFormation + Make).
# Stage B deliberately has no execute-change-set target. Cloud mutations require later approval.
# Requires for local validation: Python, make, and src/requirements-dev.txt.

SHELL          := /bin/bash
.DEFAULT_GOAL  := help
PYTHON         ?= python

PROJECT        ?= editorial-brain
PROFILE        ?= editorial-brain
REGION         ?= us-west-2
ENVIRONMENT    ?= demo
OWNER          ?= Steven
DATA_STACK     := $(PROJECT)-data-plane
COMPUTE_STACK  := $(PROJECT)-compute
PUBLIC_DEMO_STACK := $(PROJECT)-public-demo
PRODUCER_DEMO_STACK := $(PROJECT)-producer-demo
DATA_CHANGE_SET    ?= stage-b-data-review
COMPUTE_CHANGE_SET ?= stage-b-compute-review
PUBLIC_DEMO_CHANGE_SET ?= stage-d-public-demo-review
PRODUCER_DEMO_CHANGE_SET ?= stage-e-producer-demo-review
CHANGE_SET_TYPE    ?= CREATE
CONFIRM_DESTROY    ?=

EMBED_MODEL    ?= amazon.titan-embed-text-v2:0
EMBED_DIM      ?= 1024
RESERVED_CONCURRENCY ?= 0
REPORT_RESERVED_CONCURRENCY ?= 0
PUBLIC_RUN_ID   ?=
PUBLIC_API_BASE ?=
PUBLIC_UI_ORIGIN ?=
PRODUCER_API_BASE ?=
COGNITO_DOMAIN ?=
COGNITO_CLIENT_ID ?=
AUTH_DOMAIN_PREFIX ?= editorial-brain-judge-demo
PINNED_DRAFT_SHA256 ?=
STAGE_E_ENABLED ?= false
STAGE_F_ENABLED ?= false
CAMPAIGN_MAX_EXECUTIONS ?= 30
JOB_RETENTION_DAYS ?= 60
PRODUCER_JOBS_TABLE ?=
EXTRACTION_MODEL            ?= us.anthropic.claude-haiku-4-5-20251001-v1:0
EXTRACTION_FOUNDATION_MODEL ?= anthropic.claude-haiku-4-5-20251001-v1:0
SYNTHESIS_MODEL             ?= us.anthropic.claude-sonnet-5
SYNTHESIS_FOUNDATION_MODEL  ?= anthropic.claude-sonnet-5
C1_SIMILARITY_THRESHOLD     ?= 0.60
C2_SIMILARITY_THRESHOLD     ?= 0.36
C2_TOP_K                    ?= 5
EVAL_PROVIDER               ?= codex
EVAL_MODEL                  ?= gpt-5.4-mini

BUILD_DIR      := build/ingest
PACKAGED       := build/compute.packaged.yaml
REPORT_BUILD_DIR := build/report
PUBLIC_DEMO_PACKAGED := build/public-demo.packaged.yaml
PUBLIC_UI_BUILD_DIR := build/public-ui
PRODUCER_BUILD_DIR := build/producer
PRODUCER_DEMO_PACKAGED := build/producer-demo.packaged.yaml

AWS            := aws --profile $(PROFILE) --region $(REGION)

# Stack outputs are read back rather than recomputed, so the Makefile never disagrees with
# CloudFormation about what actually exists.
define stack_output
$(shell $(AWS) cloudformation describe-stacks --stack-name $(1) \
	--query "Stacks[0].Outputs[?OutputKey=='$(2)'].OutputValue" --output text)
endef

.PHONY: help
help:  ## Show this help
	@grep -hE '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) \
		| awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-20s\033[0m %s\n", $$1, $$2}'
	@echo ""
	@echo "  Safety order: validate-local -> validate-aws (after approval) -> data-change-set"
	@echo "                -> separate cost/execute approval -> compute package/change-set review"
	@echo "                -> successful synthetic run -> Stage D package/change-set review"

# ---------------------------------------------------------------------------
# Build & test
# ---------------------------------------------------------------------------

.PHONY: build
build:  ## Build the Lambda deployment package
	@$(PYTHON) -c "from pathlib import Path; import shutil; target=Path('$(BUILD_DIR)'); shutil.rmtree(target, ignore_errors=True); target.mkdir(parents=True)"
	@echo ">> installing dependencies for Lambda (linux/x86_64, py3.12)"
	@$(PYTHON) -m pip install -r src/requirements.txt -t $(BUILD_DIR) \
		--platform manylinux2014_x86_64 --implementation cp --python-version 3.12 \
		--only-binary=:all: --upgrade --quiet
	@$(PYTHON) -c "from pathlib import Path; import shutil; target=Path('$(BUILD_DIR)'); shutil.copytree('src/editorial_brain', target / 'editorial_brain', dirs_exist_ok=True); [shutil.rmtree(path) for path in list(target.rglob('__pycache__'))]"
	@echo ">> built $(BUILD_DIR)"

.PHONY: build-report
build-report: build  ## Build the future read-only report Lambda package locally
	@$(PYTHON) -c "from pathlib import Path; import shutil; source=Path('$(BUILD_DIR)'); target=Path('$(REPORT_BUILD_DIR)'); shutil.rmtree(target, ignore_errors=True); shutil.copytree(source, target)"
	@echo ">> built $(REPORT_BUILD_DIR)"

.PHONY: build-producer
build-producer: build  ## Build the authenticated Stage E/F adapter package locally
	@$(PYTHON) -c "from pathlib import Path; import shutil; source=Path('$(BUILD_DIR)'); target=Path('$(PRODUCER_BUILD_DIR)'); shutil.rmtree(target, ignore_errors=True); shutil.copytree(source, target)"
	@$(PYTHON) scripts/stage_f_registry.py package --target $(PRODUCER_BUILD_DIR)/stage_f
	@echo ">> built $(PRODUCER_BUILD_DIR)"

.PHONY: build-public-ui
build-public-ui:  ## Build UI assets with an approved HTTPS API origin; no AWS call
	@$(PYTHON) -c "import sys; ok=bool('$(PUBLIC_API_BASE)'.strip()); print('error: PUBLIC_API_BASE is required' if not ok else '>> public API origin provided'); sys.exit(0 if ok else 2)"
	@$(PYTHON) scripts/build_public_ui.py --source ui --output $(PUBLIC_UI_BUILD_DIR) \
		--api-base "$(PUBLIC_API_BASE)" --producer-api-base "$(PRODUCER_API_BASE)" \
		--cognito-domain "$(COGNITO_DOMAIN)" --cognito-client-id "$(COGNITO_CLIENT_ID)"

.PHONY: test
test:  ## Run unit tests (no AWS or database needed)
	@$(PYTHON) -m pytest tests/ -q

.PHONY: dry-run
dry-run:  ## Parse + chunk the sample corpus locally; no Bedrock, no DB
	@$(PYTHON) scripts/ingest_local.py sample-corpus/episodes --dry-run

.PHONY: lint-cfn
lint-cfn:  ## Lint all CloudFormation templates locally; no AWS call
	@$(PYTHON) -c "from cfnlint.runner import main; main()" \
		-i W3002 -- infra/data-plane.yaml infra/compute.yaml infra/public-demo.yaml infra/producer-demo.yaml

.PHONY: validate-local
validate-local: test dry-run lint-cfn  ## Run the complete local-only infrastructure validation gate
	@echo ">> local validation passed; no AWS or database call was made"

.PHONY: demo
demo:  ## Serve the local report UI + bounded fixture replay; no AWS, DB, or model call
	@$(PYTHON) scripts/demo_server.py

.PHONY: clean
clean:  ## Remove build artifacts
	@$(PYTHON) -c "from pathlib import Path; import shutil; [shutil.rmtree(Path(path), ignore_errors=True) for path in ('build', '.pytest_cache')]; [shutil.rmtree(path, ignore_errors=True) for path in list(Path('.').rglob('__pycache__'))]"

# ---------------------------------------------------------------------------
# AWS review workflow (never called by validate-local)
# ---------------------------------------------------------------------------

.PHONY: require-aws-context
require-aws-context:  ## Fail closed unless the approved Editorial Brain AWS context is active
	@$(PYTHON) -c "import sys; ok=('$(PROFILE)'=='editorial-brain' and '$(REGION)'=='us-west-2'); print('error: approved context requires PROFILE=editorial-brain REGION=us-west-2' if not ok else '>> approved profile and region selected'); sys.exit(0 if ok else 2)"
	@$(AWS) sts get-caller-identity --query "length(Account)" --output text
	@echo ">> approved AWS profile and region verified"

.PHONY: deploy
deploy:  ## BLOCKED: stack execution requires a separately approved runbook
	@echo "error: implicit deployment is disabled; create and review no-execute change sets first"
	@exit 2

.PHONY: deploy-data
deploy-data: deploy  ## BLOCKED alias retained to prevent accidental legacy use

.PHONY: deploy-compute
deploy-compute: deploy  ## BLOCKED alias retained to prevent accidental legacy use

.PHONY: deploy-public-demo
deploy-public-demo: deploy  ## BLOCKED: Stage D execution requires separate cost/change-set approval

.PHONY: validate-aws
validate-aws:  ## Stage A read-only AWS template validation; requires separate owner approval
	@echo ">> read-only validation via profile=$(PROFILE) region=$(REGION)"
	@$(AWS) cloudformation validate-template --template-body file://infra/data-plane.yaml \
		--query Description --output text
	@$(AWS) cloudformation validate-template --template-body file://infra/compute.yaml \
		--query Description --output text
	@$(AWS) cloudformation validate-template --template-body file://infra/public-demo.yaml \
		--query Description --output text
	@$(AWS) cloudformation validate-template --template-body file://infra/producer-demo.yaml \
		--query Description --output text
	@echo ">> AWS accepted all template structures (no resources or change sets created)"

.PHONY: data-change-set
data-change-set:  ## Create/describe a NO-EXECUTE data-plane change set after approval
	@echo ">> profile=$(PROFILE) region=$(REGION) stack=$(DATA_STACK) change-set=$(DATA_CHANGE_SET) type=$(CHANGE_SET_TYPE)"
	@$(AWS) cloudformation create-change-set \
		--stack-name $(DATA_STACK) \
		--change-set-name $(DATA_CHANGE_SET) \
		--change-set-type $(CHANGE_SET_TYPE) \
		--template-body file://infra/data-plane.yaml \
		--capabilities CAPABILITY_NAMED_IAM \
		--parameters \
			ParameterKey=ProjectName,ParameterValue=$(PROJECT) \
			ParameterKey=Environment,ParameterValue=$(ENVIRONMENT) \
			ParameterKey=Owner,ParameterValue=$(OWNER) \
			ParameterKey=EmbedModelId,ParameterValue=$(EMBED_MODEL) \
			ParameterKey=ExtractionModelId,ParameterValue=$(EXTRACTION_MODEL) \
			ParameterKey=ExtractionFoundationModelId,ParameterValue=$(EXTRACTION_FOUNDATION_MODEL) \
			ParameterKey=SynthesisModelId,ParameterValue=$(SYNTHESIS_MODEL) \
			ParameterKey=SynthesisFoundationModelId,ParameterValue=$(SYNTHESIS_FOUNDATION_MODEL) \
		--query "length(Id)" --output text
	@$(AWS) cloudformation wait change-set-create-complete \
		--stack-name $(DATA_STACK) --change-set-name $(DATA_CHANGE_SET)
	@$(AWS) cloudformation describe-change-set \
		--stack-name $(DATA_STACK) --change-set-name $(DATA_CHANGE_SET) \
		--query "{Status:Status,ExecutionStatus:ExecutionStatus,StatusReason:StatusReason,Changes:Changes[].ResourceChange.{Action:Action,LogicalResourceId:LogicalResourceId,ResourceType:ResourceType,Replacement:Replacement,Scope:Scope}}" \
		--output table
	@echo ">> NO EXECUTE performed"

.PHONY: package-public-demo
package-public-demo: build-report  ## Stage D Lambda upload/package; AWS write requiring approval
	$(eval ARTIFACTS := $(call stack_output,$(DATA_STACK),ArtifactsBucketName))
	@$(PYTHON) -c "import sys; ok=bool('$(ARTIFACTS)'.strip()); print('error: data-plane artifacts bucket output is required' if not ok else '>> artifacts bucket output resolved'); sys.exit(0 if ok else 2)"
	@echo ">> profile=$(PROFILE) region=$(REGION) packaging disabled report Lambda"
	@$(AWS) cloudformation package \
		--template-file infra/public-demo.yaml \
		--s3-bucket $(ARTIFACTS) \
		--s3-prefix lambda/report-api \
		--output-template-file $(PUBLIC_DEMO_PACKAGED)

.PHONY: public-demo-change-set
public-demo-change-set:  ## Create/describe a NO-EXECUTE Stage D change set after cost approval
	@$(PYTHON) -c "from pathlib import Path; import sys; ok=Path('$(PUBLIC_DEMO_PACKAGED)').is_file(); print('error: approved packaged template $(PUBLIC_DEMO_PACKAGED) is required' if not ok else '>> approved packaged template found'); sys.exit(0 if ok else 2)"
	@echo ">> profile=$(PROFILE) region=$(REGION) stack=$(PUBLIC_DEMO_STACK) change-set=$(PUBLIC_DEMO_CHANGE_SET) type=$(CHANGE_SET_TYPE)"
	@$(AWS) cloudformation create-change-set \
		--stack-name $(PUBLIC_DEMO_STACK) \
		--change-set-name $(PUBLIC_DEMO_CHANGE_SET) \
		--change-set-type $(CHANGE_SET_TYPE) \
		--template-body file://$(PUBLIC_DEMO_PACKAGED) \
		--capabilities CAPABILITY_NAMED_IAM \
		--parameters \
			ParameterKey=ProjectName,ParameterValue=$(PROJECT) \
			ParameterKey=Environment,ParameterValue=$(ENVIRONMENT) \
			ParameterKey=Owner,ParameterValue=$(OWNER) \
			ParameterKey=PublicRunId,ParameterValue=$(PUBLIC_RUN_ID) \
			ParameterKey=ProducerJobsTableName,ParameterValue=$(PRODUCER_JOBS_TABLE) \
			ParameterKey=ReportReservedConcurrency,ParameterValue=$(REPORT_RESERVED_CONCURRENCY) \
		--query "length(Id)" --output text
	@$(AWS) cloudformation wait change-set-create-complete \
		--stack-name $(PUBLIC_DEMO_STACK) --change-set-name $(PUBLIC_DEMO_CHANGE_SET)
	@$(AWS) cloudformation describe-change-set \
		--stack-name $(PUBLIC_DEMO_STACK) --change-set-name $(PUBLIC_DEMO_CHANGE_SET) \
		--query "{Status:Status,ExecutionStatus:ExecutionStatus,StatusReason:StatusReason,Changes:Changes[].ResourceChange.{Action:Action,LogicalResourceId:LogicalResourceId,ResourceType:ResourceType,Replacement:Replacement,Scope:Scope}}" \
		--output table
	@echo ">> NO EXECUTE performed; report concurrency remains $(REPORT_RESERVED_CONCURRENCY)"

.PHONY: publish-public-ui
publish-public-ui:  ## Build/upload UI after Stage D execution; AWS write requiring separate approval
	$(eval UI_BUCKET := $(call stack_output,$(PUBLIC_DEMO_STACK),UiBucketName))
	$(eval REPORT_API_URL := $(call stack_output,$(PUBLIC_DEMO_STACK),ReportApiUrl))
	@$(PYTHON) -c "import sys; ok=bool('$(UI_BUCKET)'.strip()) and bool('$(REPORT_API_URL)'.strip()); print('error: deployed Stage D stack outputs are required' if not ok else '>> Stage D outputs resolved'); sys.exit(0 if ok else 2)"
	@$(PYTHON) scripts/build_public_ui.py --source ui --output $(PUBLIC_UI_BUILD_DIR) --api-base "$(REPORT_API_URL)"
	@$(AWS) s3 sync $(PUBLIC_UI_BUILD_DIR)/ s3://$(UI_BUCKET)/ --delete \
		--cache-control 'no-store, max-age=0' --only-show-errors
	@echo ">> published only the three allowlisted UI assets; no API setting was changed"

.PHONY: package-compute
package-compute: build  ## Stage C upload/package step; AWS write requiring separate approval
	$(eval ARTIFACTS := $(call stack_output,$(DATA_STACK),ArtifactsBucketName))
	@$(PYTHON) -c "import sys; ok=bool('$(ARTIFACTS)'.strip()); print('error: data-plane stack/output is required' if not ok else '>> artifacts bucket output resolved'); sys.exit(0 if ok else 2)"
	@echo ">> profile=$(PROFILE) region=$(REGION) packaging to the data-plane artifacts bucket"
	@$(AWS) cloudformation package \
		--template-file infra/compute.yaml \
		--s3-bucket $(ARTIFACTS) \
		--s3-prefix lambda \
		--output-template-file $(PACKAGED)

.PHONY: compute-change-set
compute-change-set:  ## Create/describe a NO-EXECUTE compute change set from an approved package
	@$(PYTHON) -c "from pathlib import Path; import sys; ok=Path('$(PACKAGED)').is_file(); print('error: approved packaged template $(PACKAGED) is required' if not ok else '>> approved packaged template found'); sys.exit(0 if ok else 2)"
	@echo ">> profile=$(PROFILE) region=$(REGION) stack=$(COMPUTE_STACK) change-set=$(COMPUTE_CHANGE_SET) type=$(CHANGE_SET_TYPE)"
	@$(AWS) cloudformation create-change-set \
		--stack-name $(COMPUTE_STACK) \
		--change-set-name $(COMPUTE_CHANGE_SET) \
		--change-set-type $(CHANGE_SET_TYPE) \
		--template-body file://$(PACKAGED) \
		--capabilities CAPABILITY_IAM \
		--parameters \
			ParameterKey=ProjectName,ParameterValue=$(PROJECT) \
			ParameterKey=Environment,ParameterValue=$(ENVIRONMENT) \
			ParameterKey=Owner,ParameterValue=$(OWNER) \
			ParameterKey=EmbedModelId,ParameterValue=$(EMBED_MODEL) \
			ParameterKey=EmbedDim,ParameterValue=$(EMBED_DIM) \
			ParameterKey=ReservedConcurrency,ParameterValue=$(RESERVED_CONCURRENCY) \
			ParameterKey=ExtractionModelId,ParameterValue=$(EXTRACTION_MODEL) \
			ParameterKey=SynthesisModelId,ParameterValue=$(SYNTHESIS_MODEL) \
			ParameterKey=C1SimilarityThreshold,ParameterValue=$(C1_SIMILARITY_THRESHOLD) \
			ParameterKey=C2SimilarityThreshold,ParameterValue=$(C2_SIMILARITY_THRESHOLD) \
			ParameterKey=C2TopK,ParameterValue=$(C2_TOP_K) \
			ParameterKey=ProducerJobsTableName,ParameterValue=$(PRODUCER_JOBS_TABLE) \
		--query "length(Id)" --output text
	@$(AWS) cloudformation wait change-set-create-complete \
		--stack-name $(COMPUTE_STACK) --change-set-name $(COMPUTE_CHANGE_SET)
	@$(AWS) cloudformation describe-change-set \
		--stack-name $(COMPUTE_STACK) --change-set-name $(COMPUTE_CHANGE_SET) \
		--query "{Status:Status,ExecutionStatus:ExecutionStatus,StatusReason:StatusReason,Changes:Changes[].ResourceChange.{Action:Action,LogicalResourceId:LogicalResourceId,ResourceType:ResourceType,Replacement:Replacement,Scope:Scope}}" \
		--output table
	@echo ">> NO EXECUTE performed"

.PHONY: package-producer-demo
package-producer-demo: build-producer  ## Stage E Lambda package/upload; AWS write requiring approval
	$(eval ARTIFACTS := $(call stack_output,$(DATA_STACK),ArtifactsBucketName))
	@$(PYTHON) -c "import sys; ok=bool('$(ARTIFACTS)'.strip()); print('error: data-plane artifacts bucket output is required' if not ok else '>> artifacts bucket output resolved'); sys.exit(0 if ok else 2)"
	@$(AWS) cloudformation package \
		--template-file infra/producer-demo.yaml \
		--s3-bucket $(ARTIFACTS) \
		--s3-prefix lambda/producer-api \
		--output-template-file $(PRODUCER_DEMO_PACKAGED)

.PHONY: producer-demo-change-set
producer-demo-change-set:  ## Create/describe a NO-EXECUTE disabled Stage E change set
	@$(PYTHON) -c "from pathlib import Path; import sys; ok=Path('$(PRODUCER_DEMO_PACKAGED)').is_file(); print('error: packaged Stage E template is required' if not ok else '>> packaged Stage E template found'); sys.exit(0 if ok else 2)"
	@$(PYTHON) -c "import re,sys; value='$(PINNED_DRAFT_SHA256)'; ok=bool(re.fullmatch(r'[0-9a-f]{64}', value)); print('error: PINNED_DRAFT_SHA256 must be an exact lowercase digest' if not ok else '>> pinned draft digest supplied'); sys.exit(0 if ok else 2)"
	@$(PYTHON) -c "import sys; value=int('$(CAMPAIGN_MAX_EXECUTIONS)'); ok=1 <= value <= 30; print('error: CAMPAIGN_MAX_EXECUTIONS must be 1..30' if not ok else '>> bounded Stage F campaign cap supplied'); sys.exit(0 if ok else 2)"
	@echo ">> profile=$(PROFILE) region=$(REGION) stack=$(PRODUCER_DEMO_STACK) change-set=$(PRODUCER_DEMO_CHANGE_SET) stage-e=$(STAGE_E_ENABLED) stage-f=$(STAGE_F_ENABLED) cap=$(CAMPAIGN_MAX_EXECUTIONS)"
	@$(AWS) cloudformation create-change-set \
		--stack-name $(PRODUCER_DEMO_STACK) \
		--change-set-name $(PRODUCER_DEMO_CHANGE_SET) \
		--change-set-type $(CHANGE_SET_TYPE) \
		--template-body file://$(PRODUCER_DEMO_PACKAGED) \
		--capabilities CAPABILITY_NAMED_IAM \
		--parameters \
			ParameterKey=ProjectName,ParameterValue=$(PROJECT) \
			ParameterKey=Environment,ParameterValue=$(ENVIRONMENT) \
			ParameterKey=Owner,ParameterValue=$(OWNER) \
			ParameterKey=PublicUiOrigin,ParameterValue=$(PUBLIC_UI_ORIGIN) \
			ParameterKey=AuthDomainPrefix,ParameterValue=$(AUTH_DOMAIN_PREFIX) \
			ParameterKey=PinnedDraftSha256,ParameterValue=$(PINNED_DRAFT_SHA256) \
			ParameterKey=StageEEnabled,ParameterValue=$(STAGE_E_ENABLED) \
			ParameterKey=StageFEnabled,ParameterValue=$(STAGE_F_ENABLED) \
			ParameterKey=CampaignMaxExecutions,ParameterValue=$(CAMPAIGN_MAX_EXECUTIONS) \
			ParameterKey=JobRetentionDays,ParameterValue=$(JOB_RETENTION_DAYS) \
		--query "length(Id)" --output text
	@$(AWS) cloudformation wait change-set-create-complete \
		--stack-name $(PRODUCER_DEMO_STACK) --change-set-name $(PRODUCER_DEMO_CHANGE_SET)
	@$(AWS) cloudformation describe-change-set \
		--stack-name $(PRODUCER_DEMO_STACK) --change-set-name $(PRODUCER_DEMO_CHANGE_SET) \
		--query "{Status:Status,ExecutionStatus:ExecutionStatus,StatusReason:StatusReason,Changes:Changes[].ResourceChange.{Action:Action,LogicalResourceId:LogicalResourceId,ResourceType:ResourceType,Replacement:Replacement,Scope:Scope}}" \
		--output table
	@echo ">> NO EXECUTE performed"

.PHONY: publish-stage-e-ui
publish-stage-e-ui:  ## Publish UI with report + authenticated producer configuration after approval
	$(eval UI_BUCKET := $(call stack_output,$(PUBLIC_DEMO_STACK),UiBucketName))
	$(eval REPORT_API_URL := $(call stack_output,$(PUBLIC_DEMO_STACK),ReportApiUrl))
	$(eval PRODUCER_API_URL := $(call stack_output,$(PRODUCER_DEMO_STACK),ProducerApiBase))
	$(eval AUTH_URL := $(call stack_output,$(PRODUCER_DEMO_STACK),CognitoDomain))
	$(eval AUTH_CLIENT := $(call stack_output,$(PRODUCER_DEMO_STACK),CognitoClientId))
	@$(PYTHON) -c "import sys; values=('$(UI_BUCKET)','$(REPORT_API_URL)','$(PRODUCER_API_URL)','$(AUTH_URL)','$(AUTH_CLIENT)'); ok=all(v.strip() for v in values); print('error: deployed Stage D and Stage E outputs are required' if not ok else '>> Stage D/E outputs resolved'); sys.exit(0 if ok else 2)"
	@$(PYTHON) scripts/build_public_ui.py --source ui --output $(PUBLIC_UI_BUILD_DIR) \
		--api-base "$(REPORT_API_URL)" --producer-api-base "$(PRODUCER_API_URL)" \
		--cognito-domain "$(AUTH_URL)" --cognito-client-id "$(AUTH_CLIENT)"
	@$(AWS) s3 sync $(PUBLIC_UI_BUILD_DIR)/ s3://$(UI_BUCKET)/ --delete \
		--cache-control 'no-store, max-age=0' --only-show-errors
	@echo ">> published the three allowlisted UI assets with Stage E authentication configuration"

.PHONY: provision-judge-access
provision-judge-access:  ## Generate, set, and DPAPI-store the shared judge login after approval
	@$(PYTHON) scripts/judge_access.py provision \
		--profile "$(PROFILE)" --region "$(REGION)" --stack "$(PRODUCER_DEMO_STACK)"

.PHONY: validate-stage-e-live
validate-stage-e-live:  ## One authenticated/idempotent live review; invokes Bedrock after approval
	@$(PYTHON) scripts/validate_stage_e.py \
		--profile "$(PROFILE)" --region "$(REGION)" --stack "$(PRODUCER_DEMO_STACK)"

.PHONY: destroy
destroy:  ## Delete the stacks (reverse order; S3 buckets are retained by policy)
	@$(PYTHON) -c "import sys; ok='$(CONFIRM_DESTROY)'=='$(PROJECT)'; print('error: rerun with CONFIRM_DESTROY=$(PROJECT)' if not ok else '>> destructive confirmation accepted for $(PROJECT)'); sys.exit(0 if ok else 2)"
	@$(AWS) cloudformation delete-stack --stack-name $(COMPUTE_STACK)
	@$(AWS) cloudformation wait stack-delete-complete --stack-name $(COMPUTE_STACK)
	@$(AWS) cloudformation delete-stack --stack-name $(DATA_STACK)
	@echo ">> delete requested. Delete Stage D first if present; the scripts bucket is retained deliberately."

.PHONY: destroy-public-demo
destroy-public-demo:  ## Empty the UI bucket and delete Stage D after separate teardown approval
	@$(PYTHON) -c "import sys; ok='$(CONFIRM_DESTROY)'=='$(PROJECT)'; print('error: rerun with CONFIRM_DESTROY=$(PROJECT)' if not ok else '>> destructive confirmation accepted for Stage D'); sys.exit(0 if ok else 2)"
	$(eval UI_BUCKET := $(call stack_output,$(PUBLIC_DEMO_STACK),UiBucketName))
	@$(PYTHON) -c "import sys; ok=bool('$(UI_BUCKET)'.strip()); print('error: Stage D UI bucket output is required' if not ok else '>> exact UI bucket output resolved'); sys.exit(0 if ok else 2)"
	@$(AWS) s3 rm s3://$(UI_BUCKET)/ --recursive
	@$(AWS) cloudformation delete-stack --stack-name $(PUBLIC_DEMO_STACK)
	@$(AWS) cloudformation wait stack-delete-complete --stack-name $(PUBLIC_DEMO_STACK)
	@echo ">> Stage D stack deleted; Secrets Manager recovery behavior must be verified separately"

# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------

.PHONY: set-db-secret
set-db-secret:  ## Write the DPAPI-vault app connection into the existing AWS secret
	@$(PYTHON) scripts/local_credential_vault.py sync-aws-secret \
		--aws-profile "$(PROFILE)" --region "$(REGION)" --stack "$(DATA_STACK)"

.PHONY: provision-report-reader
provision-report-reader:  ## Create/rotate and verify the CockroachDB SELECT-only report identity
	@$(PYTHON) scripts/local_credential_vault.py provision-report-reader

.PHONY: set-report-db-secret
set-report-db-secret:  ## Write the DPAPI-vault report connection into the deployed Stage D secret
	@$(PYTHON) scripts/local_credential_vault.py sync-aws-secret \
		--aws-profile "$(PROFILE)" --region "$(REGION)" --stack "$(PUBLIC_DEMO_STACK)" \
		--vault-profile report --output-key ReportDbSecretArn

.PHONY: schema
schema:  ## Apply the CockroachDB schema (idempotent)
	@test -n "$(DATABASE_URL)" || { echo "error: DATABASE_URL is required"; exit 1; }
	@psql "$(DATABASE_URL)" -v ON_ERROR_STOP=1 -f infra/schema.sql
	@echo ">> schema applied"

.PHONY: seed
seed:  ## Load the style rule set used by check C4
	@test -n "$(DATABASE_URL)" || { echo "error: DATABASE_URL is required"; exit 1; }
	@psql "$(DATABASE_URL)" -v ON_ERROR_STOP=1 -f infra/seed/style_rules.sql
	@echo ">> style rules seeded"

# ---------------------------------------------------------------------------
# Corpus
# ---------------------------------------------------------------------------

.PHONY: upload-sample
upload-sample:  ## Copy the sample episodes to S3 (drafts are deliberately excluded)
	$(eval BUCKET := $(call stack_output,$(DATA_STACK),ScriptsBucketName))
	@$(PYTHON) -c "import sys; ok=bool('$(BUCKET)'.strip()); print('error: run the approved data-plane deployment first' if not ok else '>> scripts bucket output resolved'); sys.exit(0 if ok else 2)"
	@$(AWS) s3 sync sample-corpus/episodes/ s3://$(BUCKET)/scripts/SAMPLE/ --exclude '*' --include '*.md'
	@echo ">> uploaded to s3://$(BUCKET)/scripts/SAMPLE/"

.PHONY: upload-sample-draft
upload-sample-draft:  ## Upload only the synthetic planted-error draft; AWS write, approval required
	$(eval BUCKET := $(call stack_output,$(DATA_STACK),ScriptsBucketName))
	@$(PYTHON) -c "import sys; ok=bool('$(BUCKET)'.strip()); print('error: data-plane stack/output is required' if not ok else '>> scripts bucket output resolved'); sys.exit(0 if ok else 2)"
	@$(AWS) s3 cp sample-corpus/drafts/1010-draft.md s3://$(BUCKET)/drafts/SAMPLE/1010-draft.md
	@echo ">> uploaded the synthetic draft to drafts/SAMPLE/1010-draft.md"

.PHONY: upload-judge-draft
upload-judge-draft:  ## Upload only the second locked judge draft; AWS write, approval required
	@$(MAKE) --no-print-directory require-aws-context
	$(eval BUCKET := $(call stack_output,$(DATA_STACK),ScriptsBucketName))
	@$(PYTHON) -c "import sys; ok=bool('$(BUCKET)'.strip()); print('error: data-plane stack/output is required' if not ok else '>> scripts bucket output resolved'); sys.exit(0 if ok else 2)"
	@$(PYTHON) -c "import pathlib,sys; p=pathlib.Path('sample-corpus/drafts/1011-draft.md'); sys.exit(0 if p.is_file() else 2)"
	@$(AWS) s3 cp sample-corpus/drafts/1011-draft.md s3://$(BUCKET)/drafts/SAMPLE/1011-draft.md
	@echo ">> uploaded the locked judge draft to drafts/SAMPLE/1011-draft.md"

.PHONY: upload-stage-f-drafts
upload-stage-f-drafts:  ## Upload the 12 immutable Stage F synthetic drafts; AWS write, approval required
	@$(MAKE) --no-print-directory require-aws-context
	$(eval BUCKET := $(call stack_output,$(DATA_STACK),ScriptsBucketName))
	@$(PYTHON) scripts/stage_f_registry.py verify
	@$(PYTHON) scripts/stage_f_registry.py upload --bucket "$(BUCKET)" --profile "$(PROFILE)" --region "$(REGION)"
	@echo ">> uploaded exactly 12 immutable synthetic Stage F drafts"

.PHONY: ingest-sample
ingest-sample:  ## Ingest the sample corpus locally (same code path as the Lambda)
	@test -n "$(DATABASE_URL)" || { echo "error: DATABASE_URL is required"; exit 1; }
	@$(PYTHON) scripts/ingest_local.py sample-corpus/episodes --database-url "$(DATABASE_URL)"

.PHONY: ingest-lambda
ingest-lambda:  ## Invoke the deployed ingest Lambda over the uploaded corpus
	@$(AWS) lambda invoke \
		--function-name $(PROJECT)-ingest \
		--cli-binary-format raw-in-base64-out \
		--payload '{"prefix":"scripts/SAMPLE/"}' \
		/dev/stdout

.PHONY: retrieval-check
retrieval-check:  ## S0-13 gate: measure retrieval quality against known answers
	@test -n "$(DATABASE_URL)" || { echo "error: DATABASE_URL is required"; exit 1; }
	@$(PYTHON) scripts/retrieval_check.py --database-url "$(DATABASE_URL)"

.PHONY: calibrate-thresholds
calibrate-thresholds:  ## Measure live C1/C2 threshold bands; bounded Titan-only calibration
	@test -n "$(DATABASE_URL)" || { echo "error: DATABASE_URL is required"; exit 1; }
	@$(PYTHON) scripts/calibrate_thresholds.py --database-url "$(DATABASE_URL)" \
		--region "$(REGION)" --out build/threshold-calibration.json

.PHONY: local-model-eval
local-model-eval:  ## Score an installed model CLI on the synthetic contradiction suite
	@$(PYTHON) scripts/run_local_model_evals.py --provider "$(EVAL_PROVIDER)" \
		--model "$(EVAL_MODEL)" --out "build/evals/$(EVAL_PROVIDER)-$(EVAL_MODEL).json"

# ---------------------------------------------------------------------------
# Review agent (Sprint 1)
# ---------------------------------------------------------------------------

DRAFT ?= sample-corpus/drafts/1010-draft.md

.PHONY: review-sample
review-sample:  ## Review the planted-error draft against the ingested corpus
	@test -n "$(DATABASE_URL)" || { echo "error: DATABASE_URL is required"; exit 1; }
	@$(PYTHON) scripts/review_local.py $(DRAFT) --database-url "$(DATABASE_URL)"

.PHONY: review-lambda
review-lambda:  ## Invoke the deployed review Lambda on the uploaded draft
	@$(AWS) lambda invoke \
		--function-name $(PROJECT)-review \
		--cli-binary-format raw-in-base64-out \
		--payload '{"script_key":"drafts/SAMPLE/1010-draft.md","episode_ref":"1010-draft"}' \
		/dev/stdout

.PHONY: verify-resume
verify-resume:  ## S1-12 proof: kill a review mid-run, resume, compare findings
	@test -n "$(DATABASE_URL)" || { echo "error: DATABASE_URL is required"; exit 1; }
	@echo ">> uninterrupted baseline run"
	@$(PYTHON) scripts/review_local.py $(DRAFT) --database-url "$(DATABASE_URL)" \
		--ref resume-baseline --json > /tmp/eb-baseline.json
	@echo ">> interrupted run: hard kill after 8 units"
	@-$(PYTHON) scripts/review_local.py $(DRAFT) --database-url "$(DATABASE_URL)" \
		--ref resume-test --crash-after 8 2>/dev/null
	@echo ">> resuming the killed run"
	@$(PYTHON) scripts/review_local.py $(DRAFT) --database-url "$(DATABASE_URL)" \
		--ref resume-test --json > /tmp/eb-resumed.json
	@$(PYTHON) scripts/compare_reports.py /tmp/eb-baseline.json /tmp/eb-resumed.json

.PHONY: check-models
check-models:  ## Stage A read-only model discovery; requires separate owner approval
	@echo ">> foundation models (Anthropic + embeddings):"
	@$(AWS) bedrock list-foundation-models \
		--query "modelSummaries[?contains(modelId,'anthropic')||contains(modelId,'embed')].modelId" \
		--output table
	@echo ">> inference profiles:"
	@$(AWS) bedrock list-inference-profiles \
		--query "inferenceProfileSummaries[].inferenceProfileId" --output table

.PHONY: verify-idempotent
verify-idempotent:  ## S0-11 proof: ingest twice, assert identical row counts
	@test -n "$(DATABASE_URL)" || { echo "error: DATABASE_URL is required"; exit 1; }
	@echo ">> first ingest"
	@$(PYTHON) scripts/ingest_local.py sample-corpus/episodes --database-url "$(DATABASE_URL)" > /dev/null
	@BEFORE=$$(psql "$(DATABASE_URL)" -tAc 'SELECT count(*) FROM segments'); \
	 echo ">> second ingest"; \
	 $(PYTHON) scripts/ingest_local.py sample-corpus/episodes --database-url "$(DATABASE_URL)" > /dev/null; \
	 AFTER=$$(psql "$(DATABASE_URL)" -tAc 'SELECT count(*) FROM segments'); \
	 echo ">> segments before=$$BEFORE after=$$AFTER"; \
	 if [ "$$BEFORE" = "$$AFTER" ]; then echo "   PASS — re-ingest is idempotent (FR5)"; \
	 else echo "   FAIL — re-ingest changed row count"; exit 1; fi
