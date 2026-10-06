# =============================================================================
# backend-pipeline image build helper
# =============================================================================
#
# Default build (production):  				make image
# WIP build from a fork/different branch: 	make image-wip
# Specific repo + branch:    			    make image-from REPO=... BRANCH=... TAG=...
#
# =============================================================================

# Defaults
REPO   ?= https://github.com/cositools/nuclearizer.git
BRANCH ?= develop/em
TAG    ?= backend-pipeline:latest


MEGALIB_REPO   = https://github.com/zoglauer/megalib.git
MEGALIB_BRANCH = develop-cosi
MEGALIB_COMMIT = $$(git ls-remote $(MEGALIB_REPO) refs/heads/$(MEGALIB_BRANCH) | awk '{print $$1}')

WIP_REPO   = https://github.com/morpinma-wing/nuclearizer.git
WIP_BRANCH = wing/L0-Loader
WIP_TAG    = backend-pipeline:wip

# Production build (default :latest).
.PHONY: image
image:
	docker build \
		--build-arg NUCLEARIZER_REPO=$(REPO) \
		--build-arg NUCLEARIZER_BRANCH=$(BRANCH) \
		--build-arg NUCLEARIZER_COMMIT=$$(git ls-remote $(REPO) refs/heads/$(BRANCH) | awk '{print $$1}') \
		--build-arg MEGALIB_COMMIT=$(MEGALIB_COMMIT) \
		-t $(TAG) .

# WIP build
.PHONY: image-wip
image-wip:
	docker build \
		--build-arg NUCLEARIZER_REPO=$(WIP_REPO) \
		--build-arg NUCLEARIZER_BRANCH=$(WIP_BRANCH) \
		--build-arg NUCLEARIZER_COMMIT=$$(git ls-remote $(WIP_REPO) refs/heads/$(WIP_BRANCH) | awk '{print $$1}') \
		--build-arg MEGALIB_COMMIT=$(MEGALIB_COMMIT) \
		-t $(WIP_TAG) .

# Fully parameterized build
.PHONY: image-from
image-from:
	docker build \
		--build-arg NUCLEARIZER_REPO=$(REPO) \
		--build-arg NUCLEARIZER_BRANCH=$(BRANCH) \
		--build-arg NUCLEARIZER_COMMIT=$$(git ls-remote $(REPO) refs/heads/$(BRANCH) | awk '{print $$1}') \
		--build-arg MEGALIB_COMMIT=$(MEGALIB_COMMIT) \
		-t $(TAG) .

# list image
.PHONY: list
list:
	docker images backend-pipeline