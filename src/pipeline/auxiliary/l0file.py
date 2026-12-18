#############################################################################
# File    : l0file.py
# Author  : WingYeung Ma
# Version : 2026-11-26 - Initial version.
# Notes   : Reads a COSI L0 file (ICD file header, CCSDS packets and CRC)
#           for the auxiliary writers.
#############################################################################

from __future__ import annotations

import struct
from dataclasses import dataclass
from pathlib import Path

from sdcExceptions import CheckMode, EndOfData
from .sdc_tools import load

_stream = load("sdcReadStreamCCSDS")
crc_ccitt = _stream.crc16ccitt
sdcReadStreamCCSDS = _stream.sdcReadStreamCCSDS

COSI_IDENTIFIER = 0x434F5349
L0_HEADER = struct.Struct(">IHHIII")


@dataclass(frozen=True)
class L0Contents:
    scid: int
    start_time: int
    end_time: int
    packets: tuple          # sdcReadStreamCCSDS packets
    raw_packets: tuple      # the same packets as bytes


def read_l0(path: Path | str, apid: int) -> L0Contents:
    path = Path(path)
    data = path.read_bytes()
    if len(data) < L0_HEADER.size + 2:
        raise ValueError(f"{path}: L0 file is too short")

    stored_crc = struct.unpack(">H", data[-2:])[0]
    calculated_crc = crc_ccitt(memoryview(data)[:-2])
    if stored_crc != calculated_crc:
        raise ValueError(
            f"{path}: bad L0 CRC 0x{stored_crc:04X}; expected 0x{calculated_crc:04X}"
        )

    identifier, scid, file_apid, start_time, end_time, packet_count = L0_HEADER.unpack_from(data)
    if identifier != COSI_IDENTIFIER:
        raise ValueError(f"{path}: not a COSI L0 file")
    if file_apid != apid:
        raise ValueError(f"{path}: expected APID 0x{apid:03X}, got 0x{file_apid:03X}")

    region = memoryview(data)[L0_HEADER.size:-2]
    stream = sdcReadStreamCCSDS(
        region,
        apid=apid,
        streamingFormat=True,
        sequenceCheck=CheckMode.NONE,
    )
    packets = []
    raw_packets = []
    try:
        for packet in stream.packets():
            packets.append(packet)
            raw_packets.append(bytes(region[stream.offset:stream.offset + packet.length]))
    except EndOfData as exc:
        raise ValueError(f"{path}: truncated CCSDS packet: {exc}") from exc

    if len(packets) != packet_count:
        raise ValueError(
            f"{path}: L0 header declares {packet_count} packets, found {len(packets)}"
        )

    return L0Contents(
        scid=scid,
        start_time=start_time,
        end_time=end_time,
        packets=tuple(packets),
        raw_packets=tuple(raw_packets),
    )
