"""계좌 크기·거래당 위험 설정의 범위 검증 (2026-W50 보안 점검 낮음 config.py:631).

GHA 는 Secret 이 없으면 빈 문자열을 넣는다. 예전에는 float("") 가 import 단계에서 실행 전체를
죽였다. 이제 빈 값은 기본값, 범위를 벗어난 값은 고정 코드로 경고하고 기본값을 쓴다.
두 값은 현재 계산 경로에서 쓰이지 않으므로, 잘못된 값 하나로 손절 감시가 멈추지 않게 한다.
"""
import logging
import math

import pytest

import config


@pytest.mark.parametrize("raw", [None, "", "   "])
def test_missing_or_blank_uses_default(raw):
    env = {} if raw is None else {"ACCOUNT_SIZE": raw}
    assert config._risk_setting("ACCOUNT_SIZE", 10_000_000.0, env=env) == 10_000_000.0


@pytest.mark.parametrize("raw,expected", [("25000000", 25_000_000.0), ("0.02", 0.02), (" 0.05 ", 0.05)])
def test_valid_values_are_used(raw, expected):
    assert config._risk_setting("X", 1.0, env={"X": raw}, upper=1e12) == expected


@pytest.mark.parametrize("raw", ["abc", "nan", "inf", "-inf", "0", "-1", "1e400"])
def test_non_finite_or_non_positive_falls_back_with_fixed_code(raw, caplog):
    caplog.set_level(logging.WARNING)
    assert config._risk_setting("ACCOUNT_SIZE", 10_000_000.0, env={"ACCOUNT_SIZE": raw}) == 10_000_000.0
    messages = " ".join(record.getMessage() for record in caplog.records)
    assert "risk_setting_invalid" in messages
    assert raw not in messages


@pytest.mark.parametrize("raw", ["0.051", "1", "2"])
def test_risk_per_trade_above_cap_falls_back(raw, caplog):
    caplog.set_level(logging.WARNING)
    assert config._risk_setting("RISK_PER_TRADE", 0.01, env={"RISK_PER_TRADE": raw},
                                upper=config.RISK_PER_TRADE_MAX) == 0.01
    assert "risk_setting_invalid" in caplog.text


def test_module_values_are_finite_and_in_range():
    assert math.isfinite(config.ACCOUNT_SIZE) and config.ACCOUNT_SIZE > 0
    assert 0 < config.RISK_PER_TRADE <= config.RISK_PER_TRADE_MAX == 0.05
