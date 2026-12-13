"""공개 GHA 로그의 종목별 줄에는 가격·비율 숫자를 싣지 않는다 (2026-12-13 보안 점검 M1).

가명(SYM-xxxx)은 실행마다 같다. 같은 줄에 정확한 가격이나 변동률이 찍히면 공개 시세와
대조해 가명 뒤의 실제 종목을 되찾을 수 있고, 한 번 풀리면 지난 로그 전체가 풀린다.
그래서 GHA 에서는 종목별 줄에 숫자를 빼고, 수치는 실행 단위 집계로만 남긴다.
시장을 드러내는 문구('KR 한도' 등)도 일반 문구로 바꾼다. 로컬 실행 로그는 그대로다.

모든 값은 합성값이다. 네트워크·실제 Drive·텔레그램을 쓰지 않는다.
"""
import io
import json
import logging
import re
import types
from datetime import datetime, timezone

import pandas as pd
import pytest

import atr_calculator
import data_collector as collector
import log_masking as lm
import monitor
import stop_manager as sm
from test_collector_market_dates import Ticker, bars, instant, quote

SALT = "synthetic-salt"
KR = "999991.KS"
US = "SYNUS"
HELD = [KR, US, "AAA", "BBB", "CCC"]

_PSEUDONYM = re.compile(r"\b(?:SYM|NAME)-[0-9a-f*]{4}\b")
_ISO_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
# 가격·비율로 읽힐 수 있는 숫자: 소수, % 가 붙은 수, 세 자리 이상 정수(정수로 찍힌 원화 가격).
_NUMERIC_CLUE = re.compile(r"\d+\.\d+|\d\s*%|\d{3,}")
_MARKET_WORDS = ("KR ", "KR가", "KOSPI", "KOSDAQ", "가격제한폭", "KR suffix", "크립토 심볼", "auto_adjust")


def _public_lines(text):
    return [line for line in text.splitlines() if _PSEUDONYM.search(line)]


def _numeric_clues(line):
    body = _ISO_DATE.sub("", _PSEUDONYM.sub("", line))
    return _NUMERIC_CLUE.findall(body)


@pytest.fixture
def gha_log(monkeypatch):
    """GHA 와 같은 마스킹을 루트 핸들러에 걸고, 모든 레벨의 로그를 모은다."""
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("LOG_MASK_SALT", SALT)
    monkeypatch.setattr(lm, "_installed_filter", None)
    root = logging.getLogger()
    saved_handlers, saved_level = root.handlers[:], root.level
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    root.handlers = [handler]
    root.setLevel(logging.DEBUG)
    lm.install(HELD, salt=SALT, stream=io.StringIO())
    yield stream
    root.handlers, root.level = saved_handlers, saved_level


@pytest.fixture
def local_log(monkeypatch, caplog):
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    caplog.set_level(logging.DEBUG)
    return caplog


@pytest.fixture
def no_naver(monkeypatch):
    monkeypatch.setattr(collector, "_fetch_naver_kr_price", lambda code: None)


# ── 시나리오: 숫자를 찍던 종목별 줄을 한 번씩 모두 지나가게 한다 ──────────────────

def _collector_scenarios(monkeypatch):
    now = instant("2026-01-13T01:00:00+00:00")
    # 당일 행 업데이트(Close a → b)
    frame = bars("2026-01-12")
    collector._sync_latest_quote(Ticker(frame, quote(instant())), US, frame, now_utc=instant())
    # 부분 봉 추가(Close x)
    frame = bars("2026-01-11")
    collector._sync_latest_quote(Ticker(frame, quote(instant())), US, frame, now_utc=instant())
    # 국내 분할 의심(변동 % 와 'KR 한도')
    frame = bars("2026-01-13")
    collector._sync_latest_quote(Ticker(frame, quote(now, regularMarketPrice=132.0, regularMarketDayHigh=140.0,
                                                     regularMarketDayLow=130.0)), KR, frame, now_utc=now)
    # 교차 검증 괴리(Yahoo/Naver %)
    monkeypatch.setattr(collector, "_fetch_naver_kr_price", lambda code: 120.0)
    frame = bars("2026-01-12")
    collector._sync_latest_quote(Ticker(frame, quote(now)), KR, frame, now_utc=now)
    monkeypatch.setattr(collector, "_fetch_naver_kr_price", lambda code: None)
    # 보정 시세 왜곡(± %)
    distorted = Ticker(bars("2026-01-12", close=100.0), None, fast_price=200.0)
    monkeypatch.setattr(collector.yf, "Ticker", lambda symbol: distorted)
    collector.fetch_ohlcv(KR, now_utc=now)


def _calculator_scenarios():
    now = datetime(2026, 1, 12, 12, 0, tzinfo=timezone.utc)
    idx = pd.date_range(end="2026-01-12", periods=30, freq="D")
    base = pd.DataFrame({"Open": 100.0, "High": 101.0, "Low": 99.0, "Close": 100.0, "Volume": 1000.0}, index=idx)
    jump = base.copy()
    jump.iloc[-1, jump.columns.get_loc("Close")] = 145.0
    jump.iloc[-1, jump.columns.get_loc("High")] = 146.0
    atr_calculator.check_immediate_triggers(KR, jump, None, now_utc=now)       # 가격제한폭 초과
    broken = base.copy()
    broken.iloc[-2, broken.columns.get_loc("Close")] = -1.0
    atr_calculator.check_immediate_triggers(US, broken, None, now_utc=now)     # 전일 종가 비정상


def _stop_manager_scenarios(tmp_path, monkeypatch):
    state = tmp_path / "stops.json"
    state.write_text(json.dumps({"positions": {}, "alert_log": {}}), encoding="utf-8")
    monkeypatch.setattr(sm, "DATA_FILE", state)
    sm.add_position(US, entry_price=80.5, initial_stop=70.25, highest_high=100.75)
    sm.update_stop(US, new_stop=72.125, current_close=100.5, new_hh=101.25)         # 상향
    sm.update_stop(US, new_stop=72.1251, current_close=100.5, new_hh=101.25)        # 표시 동일 상향
    sm.update_stop(US, new_stop=60.5, current_close=100.5)                          # 하향 거부
    sm.trigger_breakeven(US)
    sm.mark_trigger_sent(US, ["STOP NEAR 2.1% (Stop=72.13)"], 100.5, 72.125)


TRIGGERS = {"AAA": ["SURGE DOWN -6.3% (손실 확대 경보)", "STOP NEAR 2.1% (Stop=90.00)"],
            "BBB": ["SURGE +7.4% (Highest High 갱신)", "VOLUME x3.2 (평균 대비 320%)"]}


def _monitor_env(tmp_path, monkeypatch):
    state = tmp_path / "monitor_stops.json"
    state.write_text(json.dumps({"positions": {}, "alert_log": {}}), encoding="utf-8")
    monkeypatch.setattr(sm, "DATA_FILE", state)

    class FakeTelegram:
        def send_message(self, text, *a, **k):
            return True
        send_long_message = send_message

        def send_photo(self, *a, **k):
            return True

        def __getattr__(self, name):
            if name.startswith("fmt_"):
                return lambda *a, **k: name
            raise AttributeError(name)

    monkeypatch.setattr(monitor, "tg", FakeTelegram())
    monkeypatch.setattr(monitor, "plot_atr_chart", lambda *a, **k: b"png")
    monkeypatch.setattr(monitor, "_problems", [])
    monkeypatch.setattr(monitor, "ALL_SYMBOLS", ["AAA", "BBB", "CCC"])
    idx = pd.date_range(end="2026-01-12", periods=30, freq="D")
    frame = pd.DataFrame({"Open": 100.0, "High": 101.0, "Low": 99.0, "Close": 100.0, "Volume": 1000.0}, index=idx)
    monkeypatch.setattr(monitor, "fetch_portfolio", lambda syms: {s: frame for s in syms})
    monkeypatch.setattr(monitor, "check_immediate_triggers",
                        lambda symbol, df, stop: types.SimpleNamespace(
                            has_trigger=bool(TRIGGERS.get(symbol)), triggers=list(TRIGGERS.get(symbol, []))))
    monkeypatch.setattr(monitor, "calc_chandelier_stop",
                        lambda symbol, df, period: None if symbol == "CCC" else types.SimpleNamespace(
                            symbol=symbol, stop_level=91.375, current_close=100.0, highest_high=110.0))
    monkeypatch.setattr(monitor, "atr_input_issue", lambda df, period: "insufficient_history")
    sm.add_position("AAA", entry_price=80.5, initial_stop=70.25, highest_high=100.75)


def _monitor_scenarios(tmp_path, monkeypatch, *, market_open=True):
    _monitor_env(tmp_path, monkeypatch)
    monkeypatch.setattr(monitor, "_is_market_active_for_triggers", lambda s: market_open)
    monitor.job_stop_check(["AAA", "BBB", "CCC"])     # 알림 전송 + Stop 상향 + 데이터 공백
    monitor.job_stop_check(["AAA", "BBB", "CCC"])     # 중복 스킵
    monitor.job_trigger_check()                        # 중복 스킵(트리거 체크 경로)


# ── GHA: 종목별 줄에 숫자가 없어야 한다 ──────────────────────────────────────────

def _assert_clean(text, *, minimum_lines):
    lines = _public_lines(text)
    assert len(lines) >= minimum_lines, text            # 시나리오가 실제로 종목별 줄을 지나갔는가
    leaks = [(line, _numeric_clues(line)) for line in lines if _numeric_clues(line)]
    assert leaks == []
    market = [line for line in lines if any(word in line for word in _MARKET_WORDS)]
    assert market == []


def test_collector_symbol_lines_carry_no_price_or_ratio(gha_log, monkeypatch, no_naver):
    _collector_scenarios(monkeypatch)
    _assert_clean(gha_log.getvalue(), minimum_lines=5)


def test_calculator_symbol_lines_carry_no_price_ratio_or_market(gha_log):
    _calculator_scenarios()
    _assert_clean(gha_log.getvalue(), minimum_lines=2)


def test_stop_manager_symbol_lines_carry_no_stop_levels(gha_log, tmp_path, monkeypatch):
    _stop_manager_scenarios(tmp_path, monkeypatch)
    _assert_clean(gha_log.getvalue(), minimum_lines=4)


@pytest.mark.parametrize("market_open", [True, False])
def test_monitor_symbol_lines_carry_no_trigger_numbers(gha_log, tmp_path, monkeypatch, market_open):
    _monitor_scenarios(tmp_path, monkeypatch, market_open=market_open)
    _assert_clean(gha_log.getvalue(), minimum_lines=2)


def test_trigger_skips_are_only_reported_as_run_totals(gha_log, tmp_path, monkeypatch):
    _monitor_scenarios(tmp_path, monkeypatch)
    text = gha_log.getvalue()
    assert not [line for line in _public_lines(text) if "중복 스킵" in line]
    assert "트리거 중복 스킵 집계" in text


def test_quote_patches_are_summarised_per_run(gha_log, monkeypatch, no_naver):
    frame = bars("2026-01-12")
    monkeypatch.setattr(collector, "fetch_ohlcv",
                        lambda symbol, lookback_days=None: collector._sync_latest_quote(
                            Ticker(frame, quote(instant())), symbol, frame, now_utc=instant()))
    collector.fetch_portfolio([US, "AAA"])
    assert "시세 보완 집계: 당일 행 업데이트 2건" in gha_log.getvalue()


def test_numeric_clue_detector_catches_the_old_formats():
    assert _numeric_clues("x SYM-ab12 Close 100.0000 → 103.0000")
    assert _numeric_clues("x SYM-ab12 → 변동 32.0% (KR 한도 31% 초과)")
    assert _numeric_clues("x SYM-ab12  72000 → 73000")
    assert not _numeric_clues("x SYM-ab12 → 마지막 날짜 2026-01-05 (8일 전)")
    assert not _numeric_clues("x 데이터 부족 — 연속 2/3회, 실패로 올리지 않음: SYM-0b02")


# ── 로컬: 기존 진단 로그는 그대로 ────────────────────────────────────────────────

def test_local_run_keeps_detailed_numbers(local_log, monkeypatch, no_naver, tmp_path):
    _collector_scenarios(monkeypatch)
    _calculator_scenarios()
    _stop_manager_scenarios(tmp_path, monkeypatch)
    text = local_log.text
    assert "Close 100.0000 → 103.0000" in text
    assert "KR 한도 31%" in text
    assert "가격제한폭" in text
    assert "Stop 상향: SYNUS  70.25 → 72.125" in text
    assert "집계" not in text


def test_fetched_stock_name_is_never_logged(gha_log, monkeypatch):
    """실행 중 새로 받은 종목명은 마스크 맵에 없으므로 로그에 싣지 않는다(보안 점검 낮음 579)."""
    import config
    monkeypatch.setattr(config, "KR_STOCK_NAMES", {})
    monkeypatch.setattr(collector.yf, "Ticker",
                        lambda symbol: types.SimpleNamespace(info={"longName": "합성비공개종목명"}))
    collector.enrich_kr_stock_names([KR])
    assert config.KR_STOCK_NAMES[KR] == "합성비공개종목명"
    assert "합성비공개종목명" not in gha_log.getvalue()
