# backend-pipeline

The COSI backend pipeline is a Cosiflow module that runs Nuclearizer from an
assembled L0 file through the L1A, L1B, and L2 GED products.

## Processing flow

```text
BRTS L0 file
  -> Cosiflow file sensor
  -> parse ICD filename and UTC day
  -> generate a run-specific Nuclearizer config
  -> run Nuclearizer once
  -> csYYYYMMDDged_00_l1a.fits
  -> csYYYYMMDDged_00_l1b.fits
  -> csYYYYMMDDged_00_l2.fits
```

The generated config changes only runtime paths. Geometry, calibration, strip
map, TAC, depth calibration, and Revan settings remain exactly as defined in the
configured `L0_to_L2.cfg` template.

## DAG tiers

COSI data reach the SDOC as three data sets, with one backend DAG for each.

| Data set | ICD stream / archive dir | Downlink | Backend DAG | Hands L2 to | Latency |
| --- | --- | --- | --- | --- | --- |
| Burst | on-board GRB trigger, `trigger/YYYY_MM/YYMMDDXXX/` | TDRSS alert packets (APIDs 0x0DA-0x0DE) | `cosidag_backend_fast` | Fast Transient Pipeline (`cosidag_GeD_prepared`) | ~1 hour |
| Full pass | transient (<12 hr), `transient/YYYY_MM/YYMMDDXXX{t,u}/` | each high-rate Malindi/Singapore pass (~7 per day) | `cosidag_backend_transient` | Comprehensive Transient Pipeline | hours to days |
| Daily | daily observation, `obs/` | all passes of a UTC day | `cosidag_backend_daily` | none (archive bundle) | ~2 weeks, delivered weekly |

## APID routing

`COSI_FSW_010 Instrument Data Processing` defines:

| APIDs | Product | Backend behavior |
|---|---|---|
| `0x0DA`-`0x0DE` | Transient GRB products | Classified as transient |
| `0x0E0`-`0x0E4` | Normal observation products | Classified as observation |

The Nuclearizer L0 loader accepts APIDs `0x0DD`, `0x0E2`, and `0x0E3`, which
share the science-event packet format defined by `COSI_FSW_010`.


## Basic L0-to-L2 run

`cosidag_backend_daily` always runs `prepare_nuclearizer_run` → `nuclearizer_l0_to_l2`
and, independently of Nuclearizer, `instr_hk_generate` (instrument housekeeping).
Every branch ends in `bundle_complete`. Missing housekeeping inputs or incomplete
products fail the run.

## Runtime paths

The Airflow service requires:

| Variable | Default |
|---|---|
| `COSI_DATA_DIR` | `/srv/cosi-sdc/data` |
| `COSI_HOST_DATA_ROOT` | `${COSI_WORKSPACE}/COSI-SDC/data` |
| `COSI_TRANSIENT_DIR` | `/srv/cosi-sdc/data/l0/transient` |
| `COSI_OBS_DIR` | `/srv/cosi-sdc/data/l0/obs` |
| `COSI_BACKEND_PRODUCT_ROOT` | `${COSI_DATA_DIR}/products/ged` |
| `COSI_TRIGGER_PRODUCT_ROOT` | `${COSI_DATA_DIR}/products/trigger` |
| `COSI_PASS_PRODUCT_ROOT` | `${COSI_DATA_DIR}/products/pass` |

```text
config/backend/template/YYYYMMDD/L0_to_L2.cfg
config/backend/template/YYYYMMDD/L0_to_L2_transient.cfg
config/backend/generated/YYYYMMDD/<L0 filename stem>_nuclearizer.cfg
config/backend/generated/YYYYMMDD/<L0 filename stem>_pass_nuclearizer.cfg
```

## Layout

```text
backend-pipeline/
├── env/                         # Image builds and Python environment
├── src/
│   ├── dags/                     # Daily, fast, full-pass, and smoke-test DAGs
│   └── pipeline/
│       ├── daily_tasks.py        # Shared daily and legacy DAG tasks
│       ├── nuclearizer_run.py    # L0 naming and Nuclearizer configs
│       ├── burst_alert.py        # Alert siblings, timing, and burst windows
│       ├── aux_products.py       # Attitude, housekeeping, catalog, and joblog
│       ├── fastp_handoff.py      # GeD input preparation and FasTP trigger
│       ├── full_pass.py          # Pass summaries and comprehensive handoff
│       └── l0_delta.py           # New packets between L0 versions
├── tests/
└── README.md
```

## Build the image

```bash
cd env
make image
```

## Hot-load the module

```bash
cd /path/to/cosiflow/env
./hot_load_module.sh backend-pipeline install   # or update, after a requirements change
```

## Backend-to-GeD handoff

Only the burst DAG (`cosidag_backend_fast`) hands off, and it always does:
every burst with L2 goes to the FasTP GeD localization.

```text
Nuclearizer, prepare_burst_window, att_generate -> prepare_ged_inputs
                                        -> trigger_fast_transient_analysis
                                        -> cosidag_GeD_prepared (FasTP)
```

Example input mapping (paths and times are illustrative):

```yaml
attitude_file: /shared/alert/native_att.fits
response_file: /shared/calibration/full_detector_response.h5
background_file: /shared/background/reference_counts.hdf5
background_exposure_s: 1000.0
tstart: 1736120000.0
tstop: 1736120010.0
quaternion_frame: icrs
quaternion_order: xyzw
# orbit_unit: km  # Override only a documented source-unit error.
# time_correction_s: -69.184  # Only the identified old Nuclearizer test output.
tsmap_nside: 16
tsmap_cpu_cores: 1
```

The Airflow process needs:

| Setting | Purpose |
| --- | --- |
| `EXTERNAL_PYTHON_COSIPY` | Absolute path to the COSIpy scientific interpreter |
| `COSI_SDC_ROOT` | Import root containing `Scripts/prepare_ged.py` |
| `FAST_GRB_LIB_DIR` | Directory containing FasTP `ged_functions.py` |
| `COSI_TRANSIENT_GED_INPUTS` | Optional station settings YAML; settings can also come from `dag_run.conf["ged"]` |

Burst preparation products live under the trigger's work directory:

```text
<trigger>/work/fast_ged/backend__<parent-run-hash>/prepared_<attempt>/
    events_all.fits
    events_window.fits
    orientation.fits
    observed.hdf5
    background_expected.hdf5
    preparation.json
    config.yaml
    data/tsmap_results.yaml
    plots/*.png
```
