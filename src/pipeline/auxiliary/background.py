# Background monitoring file from an L1a FITS file.
# GeD rates are computed from the L1a; TODO: ACS and BTO

from __future__ import annotations

from pathlib import Path

import numpy as np
from astropy.io import fits

from . import fitsbase

N_LAYERS = 4
N_ACS_ASICS = 6
N_BTO_CHANNELS = 8

def ged_rates_from_l1a(l1a_path: Path | str, timedel: float):
    import fitsio

    with fitsio.FITS(str(l1a_path), vstorage="object") as f:
        names = [hdu.get_extname() for hdu in f]
        table = f["GCT_L1A"] if "GCT_L1A" in names else f["GED_L1A"]
        time = table["TIME"][:]
        hittype = table.read(columns=["HITTYPE"])["HITTYPE"]
        detid = table.read(columns=["DETID"])["DETID"]

    t0 = np.floor(time.min() / timedel) * timedel
    n_bins = int(np.ceil((time.max() - t0) / timedel)) or 1
    bins = ((time - t0) / timedel).astype(int).clip(0, n_bins - 1)

    singlesite = np.zeros((n_bins, N_LAYERS), dtype=np.float32)
    guardring = np.zeros((n_bins, N_LAYERS), dtype=np.float32)

    for i in range(len(time)):
        ht = np.asarray(hittype[i])
        det = np.asarray(detid[i])
        normal = ht != 2
        # guard-ring strip hits count individually
        for d in det[ht == 2]:
            guardring[bins[i], int(d) % N_LAYERS] += 1
        # single-site: exactly 2 non-GR strip hits (1 LV + 1 HV), one detector
        if normal.sum() == 2 and len(set(det[normal].tolist())) == 1:
            singlesite[bins[i], int(det[normal][0]) % N_LAYERS] += 1

    singlesite /= timedel
    guardring /= timedel
    time_axis = t0 + np.arange(n_bins) * timedel
    return time_axis, singlesite, guardring


def write_bkg_file(
    path: Path | str,
    *,
    time: np.ndarray,                            # bin start times, mission seconds
    timedel: float,                              # integration time [s], ICD says 5 or 10
    obs_id: str,
    singlesite_rate: np.ndarray,                 # (n, 4) count/s
    guardring_rate: np.ndarray,                  # (n, 4)
    acs_proton_rate: np.ndarray | None = None,   # (n, 6), 0 when we have no ACS or BTO data
    acs_gamma_rate: np.ndarray | None = None,    # (n, 6)
    bto0_rate: np.ndarray | None = None,         # (n, 8)
    bto1_rate: np.ndarray | None = None,         # (n, 8)
    seqpnum: int = 1,
    verify: bool = True,
) -> Path:
    n = len(time)
    if acs_proton_rate is None:
        acs_proton_rate = np.zeros((n, N_ACS_ASICS), dtype=np.float32)
    if acs_gamma_rate is None:
        acs_gamma_rate = np.zeros((n, N_ACS_ASICS), dtype=np.float32)
    if bto0_rate is None:
        bto0_rate = np.zeros((n, N_BTO_CHANNELS), dtype=np.float32)
    if bto1_rate is None:
        bto1_rate = np.zeros((n, N_BTO_CHANNELS), dtype=np.float32)

    table = fits.BinTableHDU.from_columns(
        [
            fits.Column(name="TIME", format="D", unit="s", array=np.asarray(time, dtype=np.float64)),
            fits.Column(name="SINGLESITE_RATE", format="4E", unit="count/s", array=singlesite_rate),
            fits.Column(name="GUARDRING_RATE", format="4E", unit="count/s", array=guardring_rate),
            fits.Column(name="ACS_PROTON_RATE", format="6E", unit="count/s", array=acs_proton_rate),
            fits.Column(name="ACS_GAMMA_RATE", format="6E", unit="count/s", array=acs_gamma_rate),
            fits.Column(name="BTO0_RATE", format="8E", unit="count/s", array=bto0_rate),
            fits.Column(name="BTO1_RATE", format="8E", unit="count/s", array=bto1_rate),
        ],
        name="BACKGROUND_HK",
    )

    tstart, tstop = float(np.min(time)), float(np.max(time)) + timedel
    header = table.header
    fitsbase.add_identity(header, instrume="ALL", obs_id=obs_id,
                          date_obs=fitsbase.mission_to_iso(tstart),
                          date_end=fitsbase.mission_to_iso(tstop))
    fitsbase.add_timing(header, tstart=tstart, tstop=tstop, timedel=timedel)
    header["HDUCLASS"] = (fitsbase.HDUCLASS, "Format conforms to OGIP standard")
    header["HDUCLAS1"] = (fitsbase.HDUCLAS1, "hduclas1")
    header["HDUCLAS2"] = (fitsbase.HK_HDUCLAS2, "hduclas2")
    fitsbase.add_processing(header, seqpnum=seqpnum)
    header["CALDBVER"] = (fitsbase.CALDBVER, "CALDB index version used") 

    primary = fits.PrimaryHDU()
    fitsbase.add_identity(primary.header, instrume="ALL", obs_id=obs_id,
                          date_obs=fitsbase.mission_to_iso(tstart),
                          date_end=fitsbase.mission_to_iso(tstop))

    return fitsbase.write_verified(fits.HDUList([primary, table]), path, verify=verify)
