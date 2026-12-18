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
  -> obs/YYYY_MM/YYYYMMDD/gct/csYYYYMMDDgct_l1a.fits
  -> obs/YYYY_MM/YYYYMMDD/gct/csYYYYMMDDgct_l1b.fits
  -> obs/YYYY_MM/YYYYMMDD/gct/csYYYYMMDDgct_l2.fits
```

All Nuclearizer inputs are listed in `config/nuclearizer.yaml`:
- the template (`config/nuclearizer/L0_to_L2.cfg`) and SAA intervals, in this repository;
- the calibration files, from the Nuclearizer repository inside the image
  (`resource/calibration/COSISMEX/payload`);
- the geometry (`massmodel-cosi-payload`) and Revan settings (`massmodel-cosi-dc3`
  `Testing/Revan.cfg`), each from a repository at a pinned commit.

Nuclearizer runs through `src/pipeline/run_nuclearizer.sh`. It runs from the
geometry folder, because Geomega reads the absorption tables from `./absorptions`
of the working directory, and makes those tables with cosima the first time.

To change an input, edit that file, commit, and update the module ref in the
COSIflow `site.yaml`. The Airflow Variable `nuclearizer_config` can point a DAG
at another config file.

Before each run, `prepare_nuclearizer_run_from_config` reads the YAML and resolves
each pinned repository under
`${COSI_DATA_DIR}/config/nuclearizer/repositories/<repo>/` (cloned once, then moved
to the pinned commit when the YAML changes).
`prepare_nuclearizer_run` reads the template directly, copies the SAA file beside
the generated config, and writes the config with all paths filled in. Daily and
pass runs have separate config and SAA filenames; rerunning the same L0 file in
the same mode replaces that run's config and SAA copy.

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
and, independently of Nuclearizer, `write_instrument_hk` (instrument housekeeping).
Missing housekeeping inputs or incomplete products fail the run.

## Runtime paths

The Airflow service requires:

| Variable | Default |
|---|---|
| `COSI_DATA_DIR` | `/srv/cosi-sdc/data` |
| `COSI_HOST_DATA_ROOT` | `${COSI_WORKSPACE}/COSI-SDC/data` |
| `COSI_TRANSIENT_DIR` | `${COSI_DATA_DIR}/l0/transient` |
| `COSI_OBS_DIR` | `${COSI_DATA_DIR}/l0/obs` |
| `COSI_BACKEND_PRODUCT_ROOT` | `${COSI_DATA_DIR}/obs` |
| `COSI_TRIGGER_PRODUCT_ROOT` | `${COSI_DATA_DIR}/trigger` |
| `COSI_PASS_PRODUCT_ROOT` | `${COSI_DATA_DIR}/obs` |

```text
config/nuclearizer/repositories/<repo>/
config/backend/generated/YYYYMMDD/<L0 filename stem>_nuclearizer.cfg
config/backend/generated/YYYYMMDD/<L0 filename stem>_saa_intervals.csv
```

## Layout

```text
backend-pipeline/
├── config/
│   ├── nuclearizer.yaml          # All Nuclearizer inputs (template, calibration, geometry)
│   ├── nuclearizer/              # Template and SAA files
│   └── comprehensive.yaml        # Input set for the Comprehensive pipeline
├── env/                         # Image builds and Python environment
├── src/
│   ├── dags/                     # Daily, fast, full-pass, and smoke-test DAGs
│   └── pipeline/
│       ├── nuclearizer_run.py    # L0 naming, Nuclearizer inputs and configs
│       ├── burst_alert.py        # Alert siblings, timing, and burst windows
│       ├── aux_products.py       # Attitude, housekeeping, catalog, and joblog
│       ├── auxiliary/            # Standalone product writers and telemetry readers
│       ├── fastp_handoff.py      # GeD input preparation and FasTP trigger
│       ├── ged_preparation.py          # Event selection, binning, and background scaling
│       ├── attitude_to_orientation.py  # Native attitude to COSIpy orientation
│       ├── comprehensive_handoff.py  # Pass run folder and Comprehensive input folder
│       └── nuclearizer_l2_to_cosipy_event.py  # L2 to cosipy events
├── tests/
└── README.md
```

## Auxiliary products

The writers live in this repository alongside their Airflow task wrappers:

```text
src/pipeline/auxiliary/
    attitude.py              # APID 0x0DC attitude to SC_DATA
    ephemeris.py             # CSV and EPHPRE5 orbit input
    saa.py                   # SAA intervals from CSV or DUREVT
    background.py            # GeD rates from L1a and background FITS output
    housekeeping.py          # Daily and burst instrument housekeeping
    housekeeping_headers.json  # Required FITS header and column definitions
    catalog.py               # Bundle catalog and checksums
    joblog.py                # Processing record as HTML
    fitsbase.py              # Shared FITS headers, checksums, writing, and verification
    l0file.py                # L0 headers, packets, and CRC checks
    sdc_tools.py             # Python 3.9 compatibility for SSL's readers
```


Attitude generation requires `ephemeris_file` and an available SAA source in
`config/attitude.yaml`, or paths passed directly to the writer. Set `saa_file`
to Nuclearizer's `start,stop` CSV and/or `durevt_file` to the FD event file. The
writer uses the first existing source, CSV then DUREVT, and fails if neither
exists. CSV times are mission seconds since 2025-01-01 UTC. A path passed directly
as `saa_path` takes priority. The selected source supplies the `IN_SAA` column.

Ephemeris interpolation uses cubic Hermite curves matching the supplied positions
and velocities. Output velocity is the derivative of the position curve; times
outside the ephemeris coverage are rejected.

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

## Backend-to-Comprehensive input

The Comprehensive pipeline starts by itself when `gct/data_grbdc3_full.fits`
appears in a new `obs/YYYY_MM/<day>/` folder. After each pass, the full-pass DAG
(`cosidag_backend_transient`) writes that folder from `config/comprehensive.yaml`:

`prepare_comprehensive_run` (cosipy environment), in order:
- downloads the response, orientation and background files once from COSI's
  Wasabi storage into `${COSI_DATA_DIR}/config/comprehensive/`, checked by MD5;
- creates `obs/YYYY_MM/<day>/{auxil,gct,acs,bto}` and
  `transient/YYYY_MM/<YYMMDD><pass>{u,t}/{current,previous}/{products,plots}`;
- copies the example YAMLs and links the large files into `auxil/`;
- writes the main config with `template_settings`;

## Backend-to-GeD handoff

Only the burst DAG (`cosidag_backend_fast`) hands off, and it always does:
every burst with L2 goes to the FasTP GeD localization.

`pipeline/ged_preparation.py` selects events, converts attitude, bins against the
response, scales the background, and writes the preparation configuration.
`pipeline/attitude_to_orientation.py` converts native `SC_DATA` into COSIpy's
orientation format. Both can be called directly without Airflow, using the
COSIpy scientific interpreter and this repository's `src/` on `PYTHONPATH`.
The corresponding tests are `tests/test_ged_preparation.py` and
`tests/test_attitude_to_orientation.py`; they require that scientific environment.

```text
Nuclearizer, prepare_burst_window, write_attitude -> prepare_ged_inputs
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
