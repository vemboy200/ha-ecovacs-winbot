"""W1 Pro (4xq430, OTA 1.3.1) app frames. Request IDs replaced with ABCD and CRCs recomputed."""

from __future__ import annotations

from dataclasses import replace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.components.bluetooth import generate_ble_device

from custom_components.ecovacs_winbot.winbot import (
    Activity,
    Frame,
    FrameAssembler,
    FrameKind,
    WinbotClient,
    WinbotCommandError,
    WinbotConnectionError,
    WinbotStatus,
)
from custom_components.ecovacs_winbot.winbot.models import apply_section


@pytest.fixture
def joystick_client() -> WinbotClient:
    """A connected W1 Pro on the glass, as checked by the coordinator."""
    client = WinbotClient(generate_ble_device("AA:BB:CC:DD:0B:C4", "WINBOT_4xq430_0001"))
    client._client = MagicMock(is_connected=True)
    client.status = WinbotStatus(model_id="4xq430", state="idle", attached=True, error_codes=(0,))
    return client


@pytest.mark.parametrize(
    ("act", "crc"), [("forward", 0x26), ("backward", 0xD8), ("right", 0xA4), ("left", 0xFE)]
)
async def test_w1_pro_joystick_requests_and_reply(joystick_client: WinbotClient, act: str, crc: int) -> None:
    """A nudge writes one captured move frame and accepts its matching reply."""
    expected = (
        b'`FPmove\x0012124\x00qABCD\x00j{"body":{"data":{"act":"'
        + act.encode()
        + b'"}}}'
        + bytes([crc, 0x0A])
    )
    reply = b'`FPmove\x0012124\x00pABCD\x00j{"body":{"code":0,"msg":"ok"}}\xc5\n'

    async def respond(*args: object) -> None:
        joystick_client._handle_notify(None, bytearray(reply))

    with (
        patch("custom_components.ecovacs_winbot.winbot.client.new_msg_id", return_value="ABCD"),
        patch.object(joystick_client, "_write", side_effect=respond) as write,
    ):
        await joystick_client.joystick(act, 0)
    write.assert_awaited_once_with("move", {"act": act}, expected)


async def test_joystick_hold(joystick_client: WinbotClient) -> None:
    """The 300 ms interval includes the reply time. Releasing needs no extra command."""
    now = 0.0
    writes = []

    async def respond(command: str, data: dict[str, str]) -> Frame:
        nonlocal now
        assert (command, data) == ("move", {"act": "right"})
        writes.append(now)
        now += 0.1
        joystick_client.status = replace(joystick_client.status, state="move", motion_state="pause")
        return Frame(FrameKind.REPLY, "move", "ABCD", {"code": 0}, crc_ok=True)

    async def sleep(delay: float) -> None:
        nonlocal now
        now += delay

    with (
        patch("custom_components.ecovacs_winbot.winbot.client.asyncio") as clock,
        patch.object(joystick_client, "request", side_effect=respond),
    ):
        clock.get_running_loop.return_value.time.side_effect = lambda: now
        clock.sleep = sleep
        await joystick_client.joystick("right", 1)
    assert writes == pytest.approx([0, 0.3, 0.6, 0.9])


@pytest.mark.parametrize("interrupt", ["disconnect", "detach", "error", "bad_reply"])
async def test_joystick_interrupted(joystick_client: WinbotClient, interrupt: str) -> None:
    """Never reconnect or retry a hold after a fault, lost suction or invalid reply."""

    async def respond(*args: object) -> Frame:
        match interrupt:
            case "disconnect":
                joystick_client._client = None
            case "detach":
                joystick_client.status = replace(joystick_client.status, attached=False)
            case "error":
                joystick_client.status = replace(joystick_client.status, error_codes=(3035,))
        command = "getInfo" if interrupt == "bad_reply" else "move"
        return Frame(FrameKind.REPLY, command, "ABCD", {"code": 0}, crc_ok=True)

    with (
        patch.object(joystick_client, "request", side_effect=respond) as request,
        patch("custom_components.ecovacs_winbot.winbot.client.asyncio.sleep", new_callable=AsyncMock),
        pytest.raises(WinbotConnectionError if interrupt == "disconnect" else WinbotCommandError),
    ):
        await joystick_client.joystick("forward", 1)
    request.assert_awaited_once_with("move", {"act": "forward"})


def test_w1_pro_joystick_reports_move_while_motion_state_is_pause() -> None:
    """Use the outer state to distinguish joystick motion from idle."""
    frames = FrameAssembler().feed(
        b'`FRonCleanInfo\x00j{"body":{"code":0,"data":{"state":"move","trigger":"app","cleanState":'
        b'{"router":"auto","motionState":"pause","direction":"botLeft","times":1}}}}\x12\n'
        b'`FRonCleanInfo\x00j{"body":{"code":0,"data":{"state":"idle","trigger":"app","cleanState":'
        b'{"router":"auto","motionState":"pause","direction":"botLeft","times":1}}}}\x64\n'
    )
    moving, idle = frames
    assert all(f.crc_ok and f.kind is FrameKind.PUSH for f in frames)
    status = apply_section(WinbotStatus(), moving.command, moving.data)
    assert (status.router, status.motion_state, status.activity) == ("auto", "pause", Activity.REMOTE_CONTROL)
    status = apply_section(status, idle.command, idle.data)
    assert status.activity is Activity.IDLE
    assert not status.finished


def test_w1_pro_spot_alert_ends_activity() -> None:
    """The spot alert leaves motionState at working while state becomes idle."""
    frames = FrameAssembler().feed(
        b'`FRonCleanInfo\x00j{"body":{"code":0,"data":{"state":"clean","trigger":"app","cleanState":'
        b'{"router":"spot","motionState":"working","direction":"botLeft","times":1}}}}\x2c\n'
        b'`FRonError\x00j{"body":{"data":{"code":[3035]}}}\x57\n'
        b'`FRonCleanInfo\x00j{"body":{"code":0,"data":{"state":"idle","trigger":"alert","cleanState":'
        b'{"router":"spot","motionState":"working","direction":"botLeft","times":1}}}}\x05\n'
    )
    clean, error, alert = frames
    assert all(f.crc_ok and f.kind is FrameKind.PUSH for f in frames)
    status = apply_section(WinbotStatus(), clean.command, clean.data)
    assert status.activity is Activity.CLEANING
    status = apply_section(status, error.command, error.data)
    status = apply_section(status, alert.command, alert.data)
    assert status.error_codes == (3035,)
    assert (status.trigger, status.motion_state, status.activity) == ("alert", "working", Activity.IDLE)
    assert not status.finished
