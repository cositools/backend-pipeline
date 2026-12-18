
import binascii
import struct

import pytest

from pipeline.auxiliary import l0file
from pipeline.auxiliary import attitude


def packet(apid, sequence, payload):
    return struct.pack(">HHH", 0x0800 | apid, 0xC000 | sequence, len(payload) - 1) + payload


def l0(apid, body, count):
    content = struct.pack(">IHHIII", 0x434F5349, 1, apid, 123, 456, count) + body
    return content + struct.pack(">H", binascii.crc_hqx(content, 0xFFFF))


def test_auxiliary_readers_accept_versions_above_99():
    assert attitude.infer_sequence_number("COSI_L0_transient_alert1_2026_195_apid0x0DC_v100.dat") == "26071401"


@pytest.fixture(params=[0x0DC, 0x0C9], ids=["attitude", "shared"])
def reader(request):
    apid = request.param
    if apid == 0x0DC:
        return apid, attitude.read_l0
    return apid, lambda path: l0file.read_l0(path, apid)


def test_readers_preserve_packet_data_and_times(reader, tmp_path):
    apid, read = reader
    payloads = [struct.pack(">IH", 1_500_000_000, 17), struct.pack(">IH", 1_500_000_002, 29)]
    packets = [packet(apid, seq, data) for seq, data in zip((0x3FFF, 0), payloads)]
    path = tmp_path / "valid.dat"
    path.write_bytes(l0(apid, b"".join(packets), 2))
    result = read(path)
    if apid == 0x0DC:
        assert [item.raw for item in result.packets] == packets
        assert [item.sequence_count for item in result.packets] == [0x3FFF, 0]
    else:
        assert list(result.raw_packets) == packets
        assert [item.sequence for item in result.packets] == [0x3FFF, 0]
    assert (result.scid, result.start_time, result.end_time) == (1, 123, 456)


@pytest.mark.parametrize("count", [0, 1, 3])
def test_readers_reject_wrong_counts_including_extra_packets(reader, tmp_path, count):
    apid, read = reader
    body = packet(apid, 1, struct.pack(">IH", 123, 17)) * 2
    path = tmp_path / "bad-count.dat"
    path.write_bytes(l0(apid, body, count))
    with pytest.raises(ValueError, match="declares"):
        read(path)


@pytest.mark.parametrize("damage", ["crc", "apid", "header-fragment", "payload-fragment"])
def test_readers_reject_corrupt_packets(reader, tmp_path, damage):
    apid, read = reader
    body = packet(apid, 1, struct.pack(">IH", 123, 17))
    if damage == "apid":
        body = packet(0x0DA, 1, struct.pack(">IH", 123, 17))
    elif damage == "header-fragment":
        body += b"\x08\xdc"
    elif damage == "payload-fragment":
        body = body[:-1]
    data = l0(apid, body, 1)
    if damage == "crc":
        data = data[:-1] + bytes([data[-1] ^ 1])
    path = tmp_path / "corrupt.dat"
    path.write_bytes(data)
    with pytest.raises(ValueError):
        read(path)
