# backend-pipeline

The COSI backend pipeline packages Nuclearizer as a Cosiflow module. It subscribes to packets from BRTS - (Berkeley Realtime Telemetry System), waits until all packets have arrived, forms them into an L0 file, runs Nuclearizer to convert L0 to L2, and then triggers the downstream science pipelines: fast-transient, comprehensive, and monitored-source.

## Layout

```
backend-pipeline/
├── env/                            # cosiflow's hot_load_module.sh
│   ├── Dockerfile                  # Ubuntu 24.04
│   ├── install-megalib.sh          # ROOT + MEGAlib build
│   └── entrypoint.sh               # source MEGAlib env + exec nuclearizer "$@"
├── src/
│   ├── dags/                       # Airflow DAGs
│   └── pipeline/                   # Python helpers
└── README.md
```

## Build the image

```bash
cd env
make image
```

## Hot-load this module into a running cosiflow

```bash
cd /path/to/cosiflow/env
./hot_load_module.sh backend-pipeline install \
    -d ../../backend-pipeline/src/dags \
    -p ../../backend-pipeline/src/pipeline \
    -f ../../backend-pipeline/env
```