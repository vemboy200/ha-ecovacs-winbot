"""W1 Pro (4xq430, OTA 1.3.1) app frames. Request IDs replaced with ABCD and CRCs recomputed."""

from __future__ import annotations

from custom_components.ecovacs_winbot.winbot import (
    Activity,
    FrameAssembler,
    FrameKind,
    WinbotStatus,
    encode_request,
)
from custom_components.ecovacs_winbot.winbot.models import apply_section


def test_w1_pro_joystick_requests_and_reply() -> None:
    """The iOS joystick uses move with a single act field. The robot echoes the ID."""
    for act, crc in (("forward", 0x26), ("backward", 0xD8), ("right", 0xA4), ("left", 0xFE)):
        expected = (
            b'`FPmove\x0012124\x00qABCD\x00j{"body":{"data":{"act":"'
            + act.encode()
            + b'"}}}'
            + bytes([crc, 0x0A])
        )
        assert encode_request("move", {"act": act}, "ABCD") == expected

    (reply,) = FrameAssembler().feed(b'`FPmove\x0012124\x00pABCD\x00j{"body":{"code":0,"msg":"ok"}}\xc5\n')
    assert reply.crc_ok and reply.kind is FrameKind.REPLY
    assert (reply.command, reply.msg_id, reply.code, reply.data) == ("move", "ABCD", 0, {})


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
