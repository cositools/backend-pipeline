# End-to-end tests: APID 0x0DC input, generate, verify structure.

import math
import struct
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
from astropy.io import fits
from pipeline.auxiliary import fitsbase, l0file
from pipeline.auxiliary import attitude
from pipeline.auxiliary import saa
from pipeline.auxiliary.ephemeris import FdEphemeris

TRIGGER = 18_748_800.0  # some mission time in mid-2025
SEQUENCE = "25081201"


def _packet(
    sequence_count: int,
    time: float,
    qparams: list[tuple[float, float, float, float]],
    *,
    apid: int = attitude.APID,
) -> bytes:
    first_unix_second = fitsbase.MISSION_EPOCH_UNIX + int(time)
    packet_unix_second = first_unix_second + len(qparams)
    secondary_header = struct.pack(">II", packet_unix_second, 0)
    payload = struct.pack(">I", first_unix_second)
    payload += b"".join(struct.pack(">4f", *qparam) for qparam in qparams)
    data = secondary_header + payload
    return (
        struct.pack(">HHH", 0x0800 | apid, 0xC000 | sequence_count, len(data) - 1)
        + data
    )


def _l0(packets: list[bytes], *, scid: int, apid: int = attitude.APID) -> bytes:
    content = struct.pack(">IHHIII", 0x434F5349, scid, apid, 0, 0, len(packets))
    content += b"".join(packets)
    return content + struct.pack(">H", l0file.crc_ccitt(content))


@pytest.fixture()
def attitude_l0_path(tmp_path: Path) -> Path:
    packets = [
        _packet(
            1,
            TRIGGER - 1.0,
            [
                (0.0, 0.0, 0.0, 1.0),
                (0.0, 0.0, math.sin(0.1), math.cos(0.1)),
                (0.0, 0.0, math.sin(0.2), math.cos(0.2)),
            ],
        ),
    ]
    path = tmp_path / "COSI_L0_transient_alert1_2025_224_apid0x0DC_v01.dat"
    path.write_bytes(_l0(packets, scid=1))
    return path


@pytest.fixture()
def fd_path(tmp_path: Path) -> Path:
    lines = ["# time,x,y,z,vx,vy,vz"]
    for t in np.arange(TRIGGER - 4000, TRIGGER + 4000, 60.0):
        angle = 2 * math.pi * (t - TRIGGER) / 5700.0  # ~95 min orbit
        radius = 6.771e6
        speed = 2 * math.pi * radius / 5700.0
        lines.append(
            ",".join(
                str(v)
                for v in [
                    t,
                    radius * math.cos(angle),
                    radius * math.sin(angle),
                    0.0,
                    -speed * math.sin(angle),
                    speed * math.cos(angle),
                    0.0,
                ]
            )
        )
    path = tmp_path / "fd.csv"
    path.write_text("\n".join(lines))
    return path


@pytest.fixture()
def saa_path(tmp_path: Path) -> Path:
    start = datetime(2025, 1, 1) + timedelta(seconds=TRIGGER)
    stop = start + timedelta(seconds=1)
    path = tmp_path / "COSI.DUREVT-2.txt"
    path.write_text(
        "SAA-South-Atlantic-Anomaly\n"
        '"Start Time (UTC)","Start Orbit","Stop Time (UTC)","Stop Orbit","Duration [min]"\n'
        f"{start:%Y/%j %H:%M:%S}.000,1,{stop:%Y/%j %H:%M:%S}.000,1,0.017\n"
    )
    return path


def test_generate_structure(
    attitude_l0_path: Path, fd_path: Path, saa_path: Path, tmp_path: Path
) -> None:
    out = attitude.generate(
        attitude_l0_path,
        fd_path,
        tmp_path / "products",
        saa_path=saa_path,
    )

    assert out.name == f"cs{SEQUENCE}_att.fits"
    with fits.open(out, checksum=True) as hdul:
        assert [hdu.name for hdu in hdul] == ["PRIMARY", "SC_DATA"]

        primary = hdul[0]
        assert primary.data is None  # empty primary per ICD
        assert primary.header["TELESCOP"] == "COSI"
        assert primary.header["INSTRUME"] == "ALL"
        assert primary.header["OBS_ID"] == f"20{SEQUENCE}"
        assert primary.header["CREATOR"] == "cosi_auxiliary"
        assert primary.header.comments["CREATOR"] == "Software that create 1st the file"
        assert "OBSMODE" not in primary.header
        assert "OBJECT" not in primary.header

        sc = hdul["SC_DATA"]
        names = [c.name for c in sc.columns]
        assert names == ["START", "STOP", "SC_POSITION", "LAT_GEO", "LON_GEO", "RAD_GEO", "RA_ZENITH", "DEC_ZENITH",
                         "IN_SAA", "RA_SCZ", "DEC_SCZ", "RA_SCX", "DEC_SCX", "RA_NPOLE", "DEC_NPOLE",
                         "OBSMODE", "ROCK_ANGLE", "OBJECT", "QPARAM", "DATAMODE", "SC_VELOCITY",
                         "RA_SUN", "DEC_SUN"]
        formats = [c.format for c in sc.columns]
        assert formats == ["1D", "1D", "3E", "E", "E", "D", "E", "E", "L", "E", "E", "E", "E", "E", "E",
                           "8A", "E", "32A", "4D", "1B", "3E", "E", "E"]
        assert list(sc.data["IN_SAA"]) == [False, True, False]
        assert sc.columns["SC_POSITION"].unit == "m"
        assert sc.columns["SC_VELOCITY"].unit == "m/s"
        assert list(sc.data["OBSMODE"]) == ["SCANNING"] * 3
        assert list(sc.data["OBJECT"]) == ["NORTH"] * 3
        assert sc.header["HDUCLAS1"] == "TEMPORALDATA"
        assert "HDUCLAS2" not in sc.header
        assert sc.header["CREATOR"] == "cosi_auxiliary"
        assert "OBSMODE" not in sc.header
        assert "OBJECT" not in sc.header
        assert sc.header.comments[f"TTYPE{names.index('OBSMODE') + 1}"] == "Observing mode: SCANNING, CZA, INERTIAL"
        assert sc.header.comments[f"TTYPE{names.index('OBJECT') + 1}"] == "Object: NORTH/SOUTH for scanning mode"
        assert sc.header["MJDREFI"] == 60676
        assert sc.header["SEQPNUM"] == 1
        assert isinstance(sc.header["SEQPNUM"], int)  # integer, not string 'nn'
        assert sc.header["TIMEDEL"] == 1.0

        assert list(sc.data["START"]) == [TRIGGER - 1, TRIGGER, TRIGGER + 1]
        assert list(sc.data["STOP"]) == [TRIGGER, TRIGGER + 1, TRIGGER + 2]
        assert sc.header["TSTART"] == pytest.approx(TRIGGER - 1.0)
        assert sc.header["TSTOP"] == pytest.approx(TRIGGER + 2.0)

        state = FdEphemeris.load(fd_path).interpolate(sc.data["START"])
        assert np.allclose(sc.data["SC_POSITION"], state[:, 0:3], rtol=1e-6)
        assert np.allclose(sc.data["SC_VELOCITY"], state[:, 3:6], rtol=1e-6)

        # Test orbit: circle in the x-y plane
        assert np.all(np.abs(sc.data["LAT_GEO"]) < 0.5)
        assert np.all((-180 <= sc.data["LON_GEO"]) & (sc.data["LON_GEO"] <= 180))
        assert np.allclose(sc.data["RAD_GEO"], 6.771e6 - 6378137.0, atol=5e3)
        assert np.allclose(sc.data["DEC_ZENITH"], 0.0, atol=1e-3)
        assert np.all((0 <= sc.data["RA_ZENITH"]) & (sc.data["RA_ZENITH"] < 360))
        assert np.allclose(sc.data["DEC_NPOLE"], 90.0, atol=1e-3)
        assert np.all((0 <= sc.data["RA_SUN"]) & (sc.data["RA_SUN"] < 360))
        assert np.all(np.abs(sc.data["DEC_SUN"]) <= 23.5)
        # The test quaternions turn the body about +Z by 0, 0.2 and 0.4 rad:
        # +Z stays at the celestial pole and +X moves along the equator
        assert np.allclose(sc.data["DEC_SCZ"], 90.0)
        assert np.allclose(sc.data["RA_SCX"], np.degrees([0.0, 0.2, 0.4]), atol=1e-4)
        assert np.allclose(sc.data["DEC_SCX"], 0.0, atol=1e-4)
        # +Z is the celestial pole and the zenith is on the equator, so +Z leans 90 deg toward north
        assert np.allclose(sc.data["ROCK_ANGLE"], 90.0, atol=1e-3)


def test_ephemeris_recovers_curved_motion_and_velocity():
    # Three known trajectories and their velocities, sampled at irregular times.
    time = np.array([0., 3., 8.])
    state = np.column_stack((time**3, time**2, 2*time + 7,
                             3*time**2, 2*time, np.full(3, 2.)))
    ephemeris = FdEphemeris(time[[2, 0, 1]], state[[2, 0, 1]])
    query = np.array([0., 1.5, 3., 5., 8.])
    expected = np.column_stack((query**3, query**2, 2*query + 7,
                                3*query**2, 2*query, np.full(5, 2.)))
    np.testing.assert_allclose(ephemeris.interpolate(query), expected, rtol=1e-12, atol=1e-12)


@pytest.mark.parametrize("time", [[0.], [0., 0.], [0., np.nan], [0., np.inf]])
def test_ephemeris_rejects_unusable_sample_times(time):
    with pytest.raises(ValueError):
        FdEphemeris(np.array(time), np.zeros((len(time), 6)))


def test_window_outside_ephemeris_fails(attitude_l0_path: Path, saa_path: Path, tmp_path: Path) -> None:
    short = tmp_path / "short.csv"
    # The ephemeris starts after the attitude samples
    short.write_text(f"{TRIGGER + 10},0,0,0,0,0,0\n{TRIGGER + 20},0,0,0,0,0,0\n")
    with pytest.raises(ValueError, match="outside ephemeris coverage"):
        attitude.generate(attitude_l0_path, short, tmp_path, saa_path=saa_path)


def test_missing_durevt_does_not_write_attitude(attitude_l0_path, fd_path, tmp_path):
    output = tmp_path / "products"
    with pytest.raises(FileNotFoundError):
        attitude.generate(attitude_l0_path, fd_path, output, saa_path=tmp_path / "missing.DUREVT")
    assert not output.exists()


def test_durevt_without_saa_section_does_not_write_attitude(attitude_l0_path, fd_path, tmp_path):
    durevt = tmp_path / "invalid.DUREVT"
    durevt.write_text("UMBRA-In-Earth-umbra\n")
    output = tmp_path / "products"
    with pytest.raises(ValueError, match="no SAA"):
        attitude.generate(attitude_l0_path, fd_path, output, saa_path=durevt)
    assert not output.exists()


def test_apid_reader_rejects_non_attitude_packets(tmp_path: Path) -> None:
    path = tmp_path / "wrong.dat"
    path.write_bytes(
        _l0(
            [
                _packet(1, TRIGGER, [(0.0, 0.0, 0.0, 1.0)], apid=0x0DA),
            ],
            scid=1,
            apid=0x0DA,
        )
    )

    with pytest.raises(ValueError, match="expected APID 0x0DC"):
        attitude.read_l0(path)


def test_sequence_is_inferred_from_transient_filename() -> None:
    path = Path("COSI_L0_transient_alert1_2025_224_apid0x0DC_v01.dat")
    assert attitude.infer_sequence_number(path) == SEQUENCE


def test_apid_decoder_reads_quaternion_records(attitude_l0_path: Path) -> None:
    product = attitude.read_l0(attitude_l0_path)
    samples = attitude.decode_packets(product.packets)

    assert [sample.time for sample in samples] == [TRIGGER - 1, TRIGGER, TRIGGER + 1]
    assert samples[0].qparam == pytest.approx((0.0, 0.0, 0.0, 1.0))


def test_ephpre5_generation_matches_csv(attitude_l0_path, fd_path, saa_path, tmp_path, monkeypatch):
    monkeypatch.setattr(fitsbase, "now_iso", lambda: "2026-10-06T00:00:00")
    predicted = tmp_path / "predicted.EPHPRE5"
    lines = ['"Date (UTC)" X Y Z Vx Vy Vz']
    for time, *state in np.loadtxt(fd_path, delimiter=","):
        stamp = datetime(2025, 1, 1) + timedelta(seconds=float(time))
        # The CSV is in m and m/s, EPHPRE5 is in km and km/s
        lines.append(stamp.strftime("%Y/%j %H:%M:%S") + " " + " ".join(str(value / 1000.0) for value in state))
    predicted.write_text("\n".join(lines))
    csv_output = attitude.generate(attitude_l0_path, fd_path, tmp_path / "csv", saa_path=saa_path)
    predicted_output = attitude.generate(attitude_l0_path, predicted, tmp_path / "predicted", saa_path=saa_path)

    with fits.open(csv_output) as csv_hdus, fits.open(predicted_output) as predicted_hdus:
        for name in ("START", "SC_POSITION", "SC_VELOCITY"):
            assert np.allclose(predicted_hdus["SC_DATA"].data[name], csv_hdus["SC_DATA"].data[name], rtol=1e-6)


@pytest.mark.parametrize("source_format", ["durevt", "csv"])
def test_in_saa_from_durevt_or_csv(attitude_l0_path, fd_path, tmp_path, source_format):
    def utc(mission_seconds: float) -> str:
        return (datetime(2025, 1, 1) + timedelta(seconds=mission_seconds)).strftime("%Y/%j %H:%M:%S.000")

    header = '"Start Time (UTC)","Start Orbit","Stop Time (UTC)","Stop Orbit","Duration [min]"'
    durevt = tmp_path / "COSI.DUREVT-2.txt"
    durevt.write_text("\n".join([
        "UMBRA-In-Earth-umbra", header, f"{utc(TRIGGER - 100)},1,{utc(TRIGGER + 100)},1,3.333", "", "",
        "SAA-South-Atlantic-Anomaly", header,
        f"{utc(TRIGGER)},1,{utc(TRIGGER + 1)},1,0.017",
        f"{utc(TRIGGER + 500)},2,{utc(TRIGGER + 600)},2,1.667",
        "",
    ]))
    assert saa.read_saa_intervals(durevt).tolist() == [[TRIGGER, TRIGGER + 1], [TRIGGER + 500, TRIGGER + 600]]

    source = durevt
    if source_format == "csv":
        source = tmp_path / "saa.csv"
        source.write_text(f"start,stop\n{TRIGGER},{TRIGGER + 1}\n{TRIGGER + 500},{TRIGGER + 600}\n")
    assert saa.read_saa_intervals(source).tolist() == [[TRIGGER, TRIGGER + 1], [TRIGGER + 500, TRIGGER + 600]]

    out = attitude.generate(attitude_l0_path, fd_path, tmp_path / "products", saa_path=source)
    with fits.open(out) as hdul:
        sc = hdul["SC_DATA"]
        names = [c.name for c in sc.columns]
        assert names.index("IN_SAA") == names.index("DEC_ZENITH") + 1
        assert sc.columns["IN_SAA"].format == "L"
        assert list(sc.data["IN_SAA"]) == [False, True, False]


def test_csv_without_saa_passes_writes_false_flags(attitude_l0_path, fd_path, tmp_path):
    source = tmp_path / "saa.csv"
    source.write_text("start,stop\n")
    out = attitude.generate(attitude_l0_path, fd_path, tmp_path / "products", saa_path=source)
    with fits.open(out) as hdul:
        assert list(hdul["SC_DATA"].data["IN_SAA"]) == [False, False, False]


@pytest.mark.parametrize("contents", [
    "start,end\n1,2\n",
    "start,stop\n2,1\n",
    "start,stop\nnan,2\n",
    "start,stop\n1,inf\n",
    "start,stop\n1,2,3\n",
])
def test_invalid_saa_csv_is_rejected(tmp_path, contents):
    source = tmp_path / "saa.csv"
    source.write_text(contents)
    with pytest.raises(ValueError):
        saa.read_saa_intervals(source)


def test_spacecraft_axes_from_the_quaternion(fd_path: Path, tmp_path: Path) -> None:
    # q4 is the scalar: (sin 45, 0, 0, cos 45) turns the body 90 deg about +X, so +Z goes to -Y (RA 270, Dec 0)
    half = math.sqrt(0.5)
    samples = [
        attitude.AttitudeSample(time=TRIGGER, qparam=(half, 0.0, 0.0, half)),
        # Not a unit quaternion: no attitude
        attitude.AttitudeSample(time=TRIGGER + 1, qparam=(0.0, 0.0, 0.0, 0.0)),
    ]
    out = attitude.write_att_file(tmp_path / "att.fits", attitude=samples, ephemeris=FdEphemeris.load(fd_path),
                                  saa_intervals=np.zeros((0, 2)), obs_id=f"20{SEQUENCE}", verify=False)
    with fits.open(out) as hdul:
        sc = hdul["SC_DATA"].data
        assert sc["RA_SCZ"][0] == pytest.approx(270.0, abs=1e-4)
        assert sc["DEC_SCZ"][0] == pytest.approx(0.0, abs=1e-4)
        # +X does not move
        assert sc["RA_SCX"][0] == pytest.approx(0.0, abs=1e-4)
        assert sc["DEC_SCX"][0] == pytest.approx(0.0, abs=1e-4)
        for name in ("RA_SCZ", "DEC_SCZ", "RA_SCX", "DEC_SCX", "ROCK_ANGLE"):
            assert np.isnan(sc[name][1])
