#############################################################################
# File    : burst_alert.py
# Author  : WingYeung Ma
# Version : 2026-11-18
# Notes   : Reads the TDRSS alert L0 files (0x0DA-0x0DE) for the burst DAG.
#############################################################################

#############################################################################
# Imports
#############################################################################

from __future__ import annotations

import json
import re
import struct
from datetime import datetime, timezone
from pathlib import Path

from pipeline.nuclearizer_run import TRANSIENT_FILENAME, parse_l0_filename, work_root


#############################################################################
# Globals
#############################################################################

GPS_EPOCH_UNIX = 315964800
GPS_MINUS_UTC_S = 18
L0_HEADER = struct.Struct(">IHHIII")
COSI_IDENTIFIER = 0x434F5349
SUBSEC_40MHZ = 40_000_000
SUBSEC_4MHZ = 4_000_000
TRUNC_TICK_S = 1 / SUBSEC_4MHZ
# 0x0DA: 8-byte secondary header, then trigger seconds
TRIGGER_TIME = struct.Struct(">IIII")
LIVE_TIME_STEP_S = 0.05
LIVE_TIME_COUNTER_BITS = 20
HK_PRE_T0_S = 10.0
WINDOW_FILE = "alert_window.json"


#############################################################################
# Time Conversion
#############################################################################

def gps_to_unix(gps_seconds: float) -> float:
    return gps_seconds + GPS_EPOCH_UNIX - GPS_MINUS_UTC_S


#############################################################################
# L0 Packet Reading
#############################################################################

def _packets(path: Path):
    data = path.read_bytes()
    offset = 0
    if len(data) >= L0_HEADER.size and L0_HEADER.unpack_from(data)[0] == COSI_IDENTIFIER:
        offset = L0_HEADER.size
        data = data[:-2]

    while offset + 6 <= len(data):
        payload_length = struct.unpack_from(">H", data, offset + 4)[0] + 1
        packet_end = offset + 6 + payload_length
        if packet_end > len(data):
            raise ValueError(f"{path.name}: truncated CCSDS packet at byte {offset}")
        yield data[offset:packet_end]
        offset = packet_end


#############################################################################
# Alert File Selection
#############################################################################

def _alert_stem(path: Path) -> str:
    return re.sub(r"_apid0x[0-9a-f]{3}_v\d{2}\.dat$", "", path.name.lower())


def find_alert_file(l0_file: str | Path, apid: int) -> Path | None:
    path = Path(l0_file)
    alert_stem = _alert_stem(path)
    newest_file = None
    newest_version = -1
    for candidate in path.parent.iterdir():
        match = TRANSIENT_FILENAME.fullmatch(candidate.name)
        if match is None or _alert_stem(candidate) != alert_stem:
            continue
        version = int(match["version"])
        if (
            int(match["apid"], 16) == apid
            and version > newest_version
            and candidate.is_file()
        ):
            newest_file = candidate
            newest_version = version
    return newest_file


def check_sibling_files(trigger_l0_path: str | Path, ti) -> bool:
    trigger_l0_path = Path(trigger_l0_path)
    trigger_info = parse_l0_filename(trigger_l0_path)
    if trigger_info.product != "transient" or trigger_info.apid != 0x0DA:
        raise ValueError(f"not a transient trigger file: {trigger_l0_path}")

    files = {"trigger_file": str(trigger_l0_path)}
    for key, apid in {
        "livetime_file": 0x0DB,
        "attitude_file": 0x0DC,
        "events_file": 0x0DD,
        "acs_file": 0x0DE,
    }.items():
        path = find_alert_file(trigger_l0_path, apid)
        if path is None:
            print(f"Waiting for {key} for {trigger_l0_path.name}")
            return False
        files[key] = str(path)

    for key, path in files.items():
        ti.xcom_push(key=key, value=path)
    return True


#############################################################################
# Alert Packet Decoding
#############################################################################

def trigger_time_gps(path: Path) -> float:
    packet = next(_packets(path), None)
    if packet is None:
        raise ValueError(f"{path.name}: no 0x0DA packet")
    if len(packet) < 6 + TRIGGER_TIME.size:
        raise ValueError(f"{path.name}: 0x0DA packet too short")
    _, _, seconds, ticks = TRIGGER_TIME.unpack_from(packet, 6)
    return seconds + ticks / SUBSEC_40MHZ


def compton_event_times_gps(path: Path) -> tuple[float, float, int]:
    first = None
    last = None
    count = 0
    for packet in _packets(path):
        payload = packet[6:]
        packet_seconds = struct.unpack_from(">I", payload)[0]
        cursor = 8
        while cursor + 7 <= len(payload):
            truncated_time, hit_status, event_type = struct.unpack_from(">IHB", payload, cursor)
            if truncated_time == 0 and hit_status == 0 and event_type == 0:
                break
            if event_type > 0x0F:
                break

            seconds10 = truncated_time >> 22
            ticks = truncated_time & 0x3FFFFF
            seconds = packet_seconds - ((packet_seconds - seconds10) & 0x3FF)
            event_time = seconds + ticks * TRUNC_TICK_S
            if count == 0:
                first = last = event_time
            else:
                first = min(first, event_time)
                last = max(last, event_time)
            count += 1

            # 7-byte event header + 6 bytes per hit
            hit_count = hit_status & 0xFF
            cursor += 7 + 6 * hit_count

    if count == 0:
        raise ValueError(f"{path.name}: no Compton events")
    return first, last, count


def fee_live_times(path: str | Path) -> list[tuple[float, int]]:
    path = Path(path)
    samples = []
    for packet_number, packet in enumerate(_packets(path)):
        body = packet[14:]
        if len(body) < 8 or (len(body) - 8) % 3:
            raise ValueError(
                f"{path.name}: packet {packet_number} is {len(body)} bytes after the headers; "
                "FSW_010 0x0DB needs 8 + 3*N"
            )

        seconds, ticks = struct.unpack_from(">II", body)
        start = seconds + ticks / SUBSEC_4MHZ
        for sample_number, offset in enumerate(range(8, len(body), 3)):
            value = int.from_bytes(body[offset:offset + 3], "big")
            if value >> LIVE_TIME_COUNTER_BITS:
                raise ValueError(
                    f"{path.name}: packet {packet_number} live time {sample_number} has its top 4 bits set "
                    "(FSW_010: always zero) - not the 0x0DB format"
                )
            samples.append((start + sample_number * LIVE_TIME_STEP_S, value))

    if not samples:
        raise ValueError(f"{path.name}: no 0x0DB live times")
    return samples


#############################################################################
# Trigger ID and T0
#############################################################################

def trigger_id(trigger_time_unix: float) -> str:
    moment = datetime.fromtimestamp(trigger_time_unix, timezone.utc)
    seconds_of_day = moment.hour * 3600 + moment.minute * 60 + moment.second
    microseconds_of_day = seconds_of_day * 1_000_000 + moment.microsecond
    day_fraction = microseconds_of_day * 1000 // 86_400_000_000
    return f"{moment:%y%m%d}{day_fraction:03d}"


def alert_t0_gps(alert_file: str | Path, first_event_gps: float | None = None) -> tuple[float, str]:
    alert_file = Path(alert_file)
    if "apid0x0da" in alert_file.name.lower():
        return trigger_time_gps(alert_file), "0x0DA"

    trigger_file = find_alert_file(alert_file, 0x0DA)
    if trigger_file is not None:
        return trigger_time_gps(trigger_file), "0x0DA"

    if first_event_gps is not None:
        return first_event_gps, "first 0x0DD event"

    events_file = alert_file
    if "apid0x0dd" not in alert_file.name.lower():
        events_file = find_alert_file(alert_file, 0x0DD)
    if events_file is None:
        raise ValueError(f"{alert_file.name}: alert has neither a 0x0DA nor a 0x0DD file")
    first, _, _ = compton_event_times_gps(events_file)
    return first, "first 0x0DD event"


def alert_trigger_id(alert_file: str | Path) -> str:
    trigger_time, _ = alert_t0_gps(alert_file)
    return trigger_id(gps_to_unix(trigger_time))


#############################################################################
# Burst Window
#############################################################################

def check_same_alert(alert_files: dict) -> None:
    missing = sorted(key for key, path in alert_files.items() if not path)
    if missing:
        raise ValueError(f"alert set incomplete: no {', '.join(missing)}")

    alerts = {_alert_stem(Path(path)) for path in alert_files.values()}
    if len(alerts) > 1:
        detail = ", ".join(f"{key}={Path(alert_files[key]).name}" for key in sorted(alert_files))
        raise ValueError(f"alert set mixes files of different alerts: {detail}")


def prepare_burst_window(
    l0_file: str | Path | None = None,
    end_margin_s: float = 1e-3,
    output_root: str | Path | None = None,
    alert_files: dict | None = None,
) -> dict:
    if alert_files is not None:
        check_same_alert(alert_files)
        if l0_file is None:
            l0_file = alert_files["events_file"]
    events_file = Path(l0_file)
    first, last, count = compton_event_times_gps(events_file)
    trigger_file = alert_files.get("trigger_file") if alert_files else None
    t0, source = alert_t0_gps(trigger_file or events_file, first_event_gps=first)
    window = {
        "trigger_time": gps_to_unix(t0),
        "tstart": gps_to_unix(min(t0, first)),
        "tstop": gps_to_unix(last) + end_margin_s,
        "compton_events": count,
        "t0_source": source,
    }
    if not output_root:
        return window

    folder = work_root(parse_l0_filename(trigger_file or events_file), output_root)
    folder.mkdir(parents=True, exist_ok=True)
    window_file = folder / WINDOW_FILE
    if window_file.exists():
        previous_l0 = json.loads(window_file.read_text()).get("l0_file", "")
        if previous_l0 and _alert_stem(Path(previous_l0)) != _alert_stem(events_file):
            raise ValueError(f"trigger ID {folder.parent.name} already used by {Path(previous_l0).name}")

    record = {
        **window,
        "trigger_id": trigger_id(window["trigger_time"]),
        "hk_tstart": window["trigger_time"] - HK_PRE_T0_S,
        "hk_tstop": window["tstop"],
        "l0_file": str(events_file),
    }
    window_file.write_text(json.dumps(record, indent=2) + "\n")
    return window
