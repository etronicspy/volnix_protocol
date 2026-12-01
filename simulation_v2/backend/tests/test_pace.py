"""Unit tests for adaptive declare attempt window (canon §6.2)."""

import pytest

from volnix.node.pace import (
    BASE_BLOCK_TIME,
    T_MIN,
    TIME_SCALE_DEFAULT,
    AttemptPace,
    normalize_time_scale,
)


def test_empty_halves_down_to_one():
    p = AttemptPace()
    assert p.attempt_window_sec == 60
    expected = [30, 15, 7, 3, 1, 1]
    for want in expected:
        assert p.on_empty_attempt() == want
        assert p.attempt_window_sec == want
    assert p.missed_budget_sec == 60 + 30 + 15 + 7 + 3 + 1


def test_debt_from_missed_budget_catchup_then_reset():
    p = AttemptPace()
    p.missed_budget_sec = 150  # 2 target minutes
    p.attempt_window_sec = 1
    # First valid: convert → debt=2, T=1 (do not consume debt on same success)
    assert p.on_valid_block() == T_MIN
    assert p.pace_debt_blocks == 2
    assert p.missed_budget_sec == 0
    # Second: debt→1, T=1
    assert p.on_valid_block() == T_MIN
    assert p.pace_debt_blocks == 1
    # Third: debt→0, T=60
    assert p.on_valid_block() == BASE_BLOCK_TIME
    assert p.pace_debt_blocks == 0
    assert p.attempt_window_sec == BASE_BLOCK_TIME


def test_valid_without_missed_stays_at_base():
    p = AttemptPace()
    assert p.on_valid_block() == BASE_BLOCK_TIME
    assert p.pace_debt_blocks == 0
    assert p.missed_budget_sec == 0


def test_one_minute_missed_starts_catchup_t1():
    p = AttemptPace()
    p.on_empty_attempt()  # missed=60, T=30
    assert p.on_valid_block() == T_MIN  # debt=1, next window T=1
    assert p.pace_debt_blocks == 1
    assert p.on_valid_block() == BASE_BLOCK_TIME
    assert p.pace_debt_blocks == 0


def test_reset():
    p = AttemptPace()
    p.on_empty_attempt()
    p.on_empty_attempt()
    p.reset()
    assert p.attempt_window_sec == BASE_BLOCK_TIME
    assert p.missed_budget_sec == 0
    assert p.pace_debt_blocks == 0


def test_snapshot_compat_produce_interval():
    p = AttemptPace()
    p.on_empty_attempt()
    snap = p.snapshot()
    assert snap["attempt_window_sec"] == 30
    assert snap["time_scale"] == float(TIME_SCALE_DEFAULT)
    assert snap["wall_sleep_sec"] == pytest.approx(30 / TIME_SCALE_DEFAULT)
    assert snap["produce_interval_sec"] == pytest.approx(30 / TIME_SCALE_DEFAULT)
    assert snap["base_block_time"] == 60


def test_wall_sleep_with_time_scale():
    p = AttemptPace()
    assert p.attempt_window_sec == 60
    assert p.time_scale == float(TIME_SCALE_DEFAULT)
    assert p.wall_sleep_sec() == pytest.approx(60 / TIME_SCALE_DEFAULT)
    p.set_time_scale(100)
    p.attempt_window_sec = 30
    assert p.wall_sleep_sec() == pytest.approx(0.3)
    p.set_time_scale(10)
    assert p.wall_sleep_sec() == pytest.approx(3.0)
    p.set_time_scale(10000)
    p.attempt_window_sec = 60
    assert p.wall_sleep_sec() == pytest.approx(60 / 10000)
    p.set_time_scale(60)  # snap nearest → 100
    assert p.time_scale == 100.0
    assert normalize_time_scale(90) == 100
    assert normalize_time_scale(200) == 250
