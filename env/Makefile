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

# Example Override
WIP_REPO   = https://github.com/example/nuclearizer.git
WIP_BRANCH = example/dev
WIP_TAG    = backend-pipeline:wip

.PHONY: image
image:
	docker build -t $(TAG) .

# WIP build
.PHONY: image-wip
image-wip:
	docker build \
		--build-arg NUCLEARIZER_REPO=$(WIP_REPO) \
		--build-arg NUCLEARIZER_BRANCH=$(WIP_BRANCH) \
		-t $(WIP_TAG) .

# Fully parameterized build
.PHONY: image-from
image-from:
	docker build \
		--build-arg NUCLEARIZER_REPO=$(REPO) \
		--build-arg NUCLEARIZER_BRANCH=$(BRANCH) \
		-t $(TAG) .

# list image
.PHONY: list
list:
	docker images backend-pipeline