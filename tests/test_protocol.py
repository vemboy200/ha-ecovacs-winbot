"""Tests for the Winbot protocol helpers."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.components.bluetooth import generate_ble_device

from custom_components.ecovacs_winbot.winbot import CleanMode, WinbotClient, WinbotStatus, redact
from custom_components.ecovacs_winbot.winbot.models import apply_info, apply_section, parse_stats
from custom_components.ecovacs_winbot.winbot.protocol import crc8, decode_frame


def test_redact_hides_robot_identifiers() -> None:
    """Serial number, device id and MAC are replaced; everything else is kept."""
    body = {
        "code": 0,
        "data": {
            "getRobotInfo": {"SN": "SERIAL", "MAC": "AABBCCDDEEFF", "DID": "device-id", "SVER": "2.6.0"},
            "getError": {"code": [0]},
            "list": [{"SN": "SERIAL"}],
        },
    }
    assert redact(body) == {
        "code": 0,
        "data": {
            "getRobotInfo": {
                "SN": "**REDACTED**",
                "MAC": "**REDACTED**",
                "DID": "**REDACTED**",
                "SVER": "2.6.0",
            },
            "getError": {"code": [0]},
            "list": [{"SN": "**REDACTED**"}],
        },
    }
    # The original is untouched; the integration still reads the serial for the device registry.
    assert body["data"]["getRobotInfo"]["SN"] == "SERIAL"


def test_robot_info_kept_whole() -> None:
    """getRobotInfo fills the firmware and model id and keeps the raw section, BVER and VVER included."""
    section = {"MID": "b7oysg", "SVER": "2.6.0", "BVER": "K13_V316.03.08", "VVER": "10.0.8"}
    status = apply_info(WinbotStatus(), {"getRobotInfo": section})
    assert status.firmware == "2.6.0"
    assert status.model_id == "b7oysg"
    assert status.robot_info == section


def test_firmware_from_ota_status() -> None:
    """Models without SVER (the Mini 2) get the firmware version from getOTAStatus; SVER wins when present."""
    mini_2 = {
        "getRobotInfo": {"MID": "zbsb7p", "VVER": "100.4.8.2", "BVER": "K13_V316.03.08"},
        "getOTAStatus": {"status": "idle", "progress": 1, "ver": "3.6.0"},
    }
    assert apply_info(WinbotStatus(), mini_2).firmware_version == "3.6.0"
    w2 = {
        "getRobotInfo": {"SVER": "2.6.0"},
        "getOTAStatus": {"status": "idle", "progress": 1, "ver": "2.6.0"},
    }
    assert apply_info(WinbotStatus(), w2).firmware_version == "2.6.0"


def test_parse_stats() -> None:
    """Only plain integer counters are read; everything is kept in raw."""
    data = {"charge_count": 31, "no_water_count": True, "fall_count": [0], "glass_area": 1600}
    stats = parse_stats(data)
    assert stats.charge_count == 31
    assert stats.no_water_count is None
    assert stats.fall_count is None
    assert stats.raw == data
    assert stats.power_presses is None


def test_parse_stats_w1_pro() -> None:
    """The W1 Pro has its own name for the out-of-water count, and no charge or fall count."""
    stats = parse_stats({"NoWaterTimes": 3, "cleanCount": 12, "powerCount": 20})
    assert (stats.no_water_count, stats.charge_count, stats.fall_count) == (3, None, None)


def test_parse_stats_buttons() -> None:
    """The mapped key_count positions are named; a short or odd list gives None."""
    stats = parse_stats({"key_count": [1, 13, 11, 0, 152, 0]})
    assert (stats.power_presses, stats.mode_presses, stats.cable_reel_presses) == (13, 11, 152)
    stats = parse_stats({"key_count": [1, "x"]})
    assert (stats.power_presses, stats.mode_presses, stats.cable_reel_presses) == (None, None, None)


@pytest.mark.parametrize(("angle", "sent"), [(45, 45), (0, 360), (360, 360)])
async def test_move(angle: int, sent: int) -> None:
    """One wheelMove, as the app sends it; 0 goes out as 360, the app's value for up."""
    client = WinbotClient(generate_ble_device("AA:BB:CC:DD:0B:C4", "WINBOT_TEST_0001"))
    with patch.object(client, "send", AsyncMock()) as send:
        await client.move(angle, 3)
    send.assert_awaited_once_with("wheelMove", {"angle": sent, "speed": 3, "act": "move"})


async def test_drive_repeats_every_100_ms() -> None:
    """drive repeats wheelMove about every 100 ms for the duration; 0 sends it once."""
    client = WinbotClient(generate_ble_device("AA:BB:CC:DD:0B:C4", "WINBOT_TEST_0001"))
    with patch.object(client, "send", AsyncMock()) as send:
        await client.drive(90, 2, 0)
        assert send.await_count == 1
        send.reset_mock()
        await client.drive(90, 2, 0.35)
    # Sends at about 0, 0.1, 0.2 and 0.3 s; a slow test machine may fit one fewer.
    assert 3 <= send.await_count <= 4
    send.assert_awaited_with("wheelMove", {"angle": 90, "speed": 2, "act": "move"})


def _push(command: str, body: bytes, *, corrupt: bool = False) -> bytes:
    inner = command.encode() + b"\0j" + body
    crc = crc8(inner) ^ (0xFF if corrupt else 0)
    return b"`FR" + inner + bytes([crc]) + b"\n"


@pytest.mark.parametrize(("corrupt", "level"), [(False, 3), (True, None)])
def test_push_with_bad_crc_is_dropped(corrupt: bool, level: int | None) -> None:
    """A push is applied only when its CRC is valid."""
    client = WinbotClient(generate_ble_device("AA:BB:CC:DD:0B:C4", "WINBOT_TEST_0001"))
    body = b'{"body":{"code":0,"data":{"value":3,"isCharging":0,"isEnergize":0,"isLow":0}}}'
    client._handle_notify(None, bytearray(_push("onBatteryInfo", body, corrupt=corrupt)))
    assert client.status.battery_level == level


def _inner_with_crc(crc: int) -> bytes:
    """Return a push (without its first 3 bytes and CRC) whose computed CRC is crc."""
    for value in range(5000):
        inner = b'onTest\0j{"body":{"data":{"value":%d}}}' % value
        if crc8(inner) == crc:
            return inner
    raise AssertionError(f"no frame found for CRC {crc:#x}")


@pytest.mark.parametrize(("computed", "sent"), [(0x0A, 0x14), (0x5C, 0x66), (0x60, 0x6A)])
def test_substituted_crc_is_accepted(computed: int, sent: int) -> None:
    """Newline, backslash and backtick CRCs arrive 10 higher; both forms are valid."""
    inner = _inner_with_crc(computed)
    assert decode_frame(b"`FR" + inner + bytes([sent])).crc_ok
    assert decode_frame(b"`FR" + inner + bytes([computed])).crc_ok
    assert not decode_frame(b"`FR" + inner + bytes([sent + 1])).crc_ok


def test_other_crcs_have_no_substitute() -> None:
    """A CRC 10 higher than an ordinary one is still wrong, and an ordinary 0x6A is still right."""
    assert not decode_frame(b"`FR" + _inner_with_crc(0x20) + b"\x2a").crc_ok
    assert decode_frame(b"`FR" + _inner_with_crc(0x6A) + b"\x6a").crc_ok


def _battery(value: int, *, plugged_in: bool) -> dict[str, int]:
    return {"isEnergize": int(plugged_in), "value": value, "isLow": 0}


@pytest.mark.parametrize(
    ("model_id", "value", "percent"),
    [
        ("4xq430", 85, 85),
        ("4xq430", 4, 4),
        ("b7oysg", 4, 80),
        ("b7oysg", 0, 0),
        ("63y3bt", 4, 80),
        ("63y3bt", 85, 85),
    ],
)
def test_battery_percent(model_id: str, value: int, percent: int) -> None:
    """The level is a percentage on the W1 Pro and 5 steps elsewhere, unless it's above 5."""
    info = {
        # The battery comes before the model here, and the W2 Pro Omni always reports isEnergize 1.
        "getBatteryInfo": _battery(value, plugged_in=model_id == "b7oysg"),
        "getRobotInfo": {"MID": model_id},
    }
    assert apply_info(WinbotStatus(), info).battery_percent == percent


def test_w1_pro_battery_while_plugged_in() -> None:
    """The W1 Pro sends 0 while plugged in, so the last reading is kept."""
    plugged_in = _battery(0, plugged_in=True)
    # A push before the model is known.
    status = apply_section(WinbotStatus(), "onBatteryInfo", plugged_in)
    assert status.battery_percent is None
    status = apply_info(status, {"getRobotInfo": {"MID": "4xq430"}, "getBatteryInfo": plugged_in})
    assert status.battery_percent is None
    assert status.powered is True

    status = apply_section(status, "onBatteryInfo", _battery(85, plugged_in=False))
    status = apply_section(status, "onBatteryInfo", plugged_in)
    assert status.battery_percent == 85
    # Empty while unplugged is a real reading.
    assert apply_section(status, "onBatteryInfo", _battery(0, plugged_in=False)).battery_percent == 0


async def test_mini_2_clean_has_ts_and_seq() -> None:
    """The Mini 2 gets ts and a counting seq on every clean, and windowType for Spot (issue #37)."""
    client = WinbotClient(generate_ble_device("AA:BB:CC:DD:0B:C4", "WINBOT_zbsb7p_0001"))
    with (
        patch.object(client, "request", AsyncMock()) as request,
        patch("custom_components.ecovacs_winbot.winbot.client.time.time", return_value=1798626767.5),
    ):
        await client.start(CleanMode.SPOT, border=False)
        await client.pause()
        await client.resume()
        await client.stop()
        await client.return_home()
    sent = [call.args[1] for call in request.await_args_list]
    assert sent[0] == {
        "ts": 1798626767,
        "act": "start",
        "content": {"duration": 0, "border": 0, "type": "spot", "direction": "normal", "windowType": "inner"},
        "seq": 1,
    }
    assert [(data["act"], data["seq"]) for data in sent] == [
        ("start", 1),
        ("pause", 2),
        ("resume", 3),
        ("stop", 4),
        ("start", 5),
    ]
    assert all(data["ts"] == 1798626767 for data in sent)


async def test_other_models_clean_without_ts_and_seq() -> None:
    """Other models get the clean commands as the W2 Pro Omni's app sends them."""
    client = WinbotClient(generate_ble_device("AA:BB:CC:DD:0B:C4", "WINBOT_b7oysg_0001"))
    with patch.object(client, "request", AsyncMock()) as request:
        await client.start(CleanMode.SPOT, border=False)
        await client.pause()
    request.assert_any_await(
        "clean",
        {"act": "start", "content": {"duration": 0, "border": 0, "type": "spot", "direction": "normal"}},
        answer_push="onCleanInfo",
    )
    assert all("ts" not in call.args[1] and "seq" not in call.args[1] for call in request.await_args_list)


async def test_mini_2_from_status_model_id() -> None:
    """The model id from getInfo counts too, for a robot heard without its name."""
    client = WinbotClient(generate_ble_device("AA:BB:CC:DD:0B:C4", None))
    client.status = WinbotStatus(model_id="zbsb7p")
    with patch.object(client, "request", AsyncMock()) as request:
        await client.stop()
    assert request.await_args.args[1]["seq"] == 1
