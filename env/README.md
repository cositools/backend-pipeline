# backend-pipeline image — build & test patterns

This directory defines the Nuclearizer image and the SDC Python environment.
Run the `Makefile` targets from this directory.

## Quick start

```bash
# Production build — pulls cositools/nuclearizer @ v1.0.1 (release tag)
make image

# Test build from a fork branch — pulls morpinma-wing/nuclearizer @ wing/L0-Loader
make image-wip

# Anywhere else
make image-from REPO=https://... BRANCH=somebranch TAG=backend-pipeline:foo

# See what you have
make list

# Wipe all backend-pipeline images
make clean
```

## Files in this directory

| File | Purpose |
|---|---|
| `Dockerfile` | Image definition. `NUCLEARIZER_REPO`/`NUCLEARIZER_BRANCH` are `ARG`s, overridable via `--build-arg`. |
| `install-megalib.sh` | Installs ROOT 6.36 + MEGAlib (develop-cosi at the fixed commit `MEGALIB_COMMIT` from the `Dockerfile`). Also writes `/etc/profile.d/megalib.sh` with the `cd $ROOTSYS` workaround for `thisroot.sh`. |
| `entrypoint.sh` | On container start: source `megalib.sh`, then `exec nuclearizer "$@"`. Accepts a `bash`/`shell` arg to drop into an interactive shell instead. |
| `Makefile` | Build helpers (see above). |

## Switching which image a DAG uses

DAGs read the image tag from an Airflow Variable. To switch what `cosidag_hello` and `cosidag_backend_daily` spawn:

```bash
# Use the WIP image
docker exec cosi_airflow_v2 airflow variables set backend_pipeline_image backend-pipeline:wip

# Back to production
docker exec cosi_airflow_v2 airflow variables set backend_pipeline_image backend-pipeline:latest

# What's currently set?
docker exec cosi_airflow_v2 airflow variables get backend_pipeline_image
```

Or edit it via the UI: **Admin → Variables → backend_pipeline_image**.
Changes apply to the next DAG run; no Airflow restart needed.

## Recipe — testing a feature branch end-to-end

```bash
# 1. Build the WIP image. Override WIP_REPO/WIP_BRANCH in the Makefile if needed.
make image-wip

# 2. Tell DAGs to use it
docker exec cosi_airflow_v2 airflow variables set backend_pipeline_image backend-pipeline:wip

# 3. Trigger cosidag_hello in the UI — should pass the 5 smoke checks.

# 4. Trigger cosidag_backend_daily with an assembled 0x0E2 .dat file in
#    COSI_OBS_DIR. Products go under COSI_BACKEND_PRODUCT_ROOT/YYYYMMDD/.
```
