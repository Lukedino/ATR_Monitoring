"""즉각 대응 알림 상태 변화 기준 중복 억제(2026-12-06) — 합성 종목만 쓴다."""
from datetime import datetime, timezone
import json

import pytest

import stop_manager as sm
import telegram_bot as tg


SYM = "TEST1"                      # 미국 규칙(뉴욕 날짜)을 따르는 합성 종목
DOWN = ["SURGE DOWN -6.0% (손실 확대 경보)"]
DOWN_GAP = ["SURGE DOWN -6.0% (손실 확대 경보)", "GAP DOWN -3.5% (Stop 즉시 이탈 위험)"]
DOWN_VOL = ["SURGE DOWN -6.0% (손실 확대 경보)", "VOLUME x3.4 (평균 대비 340%)"]
UP = ["SURGE +6.0% (Highest High 갱신)"]
NEAR = ["STOP NEAR 3.0% (Stop=95.00)"]
DOWN_NEAR = ["STOP NEAR 3.0% (Stop=95.00)", "SURGE DOWN -6.0% (손실 확대 경보)"]
BREACH = ["STOP BREACH 1.0% 하회 (Stop=95.00) — 손절선 이탈"]
MISMATCH = ["STOP MISMATCH 등록 Stop 이 현재가의 9.0배 (Stop=900.00) — 분할·데이터 점검 후 재등록 필요"]


def utc(value):
    return datetime.fromisoformat(value).replace(tzinfo=timezone.utc)


# 뉴욕 같은 날(2026-12-07 월)의 실행 시각들 — 23시·03시 KST 에 해당
OPEN = utc("2026-12-07T14:40")
LATER = utc("2026-12-07T18:10")
LATEST = utc("2026-12-07T20:30")
NEXT_DAY = utc("2026-12-08T14:40")


@pytest.fixture
def state(tmp_path, monkeypatch):
    path = tmp_path / "state.json"
    path.write_text('{"positions": {}, "alert_log": {}}', encoding="utf-8")
    monkeypatch.setattr(sm, "DATA_FILE", path)
    monkeypatch.delenv(sm.ALERT_DEDUPE_ENV, raising=False)
    return path


def send_if_needed(triggers, close, stop, when):
    """monitor 와 같은 순서: 판단 → (전송 성공 가정) → 기록."""
    if sm.should_send_trigger_alert(SYM, triggers, close, stop, now_utc=when):
        sm.mark_trigger_sent(SYM, triggers, close, stop, now_utc=when)
        return True
    return False


# ── 반복 억제 ────────────────────────────────────────────────────────────────
def test_first_trigger_is_sent(state):
    assert send_if_needed(DOWN, 90.0, 80.0, OPEN) is True


@pytest.mark.parametrize("again", [DOWN, DOWN_GAP, DOWN_VOL])
def test_same_situation_repeats_are_suppressed_even_when_items_or_price_drift(state, again):
    # 옛 규칙은 VOLUME·GAP 이 붙거나 가격이 5% 넘게 움직이면 매번 다시 보냈다.
    assert send_if_needed(DOWN, 90.0, 80.0, OPEN) is True
    assert send_if_needed(again, 86.0, 80.0, LATER) is False      # 4% 더 빠짐(5% 미만)
    assert send_if_needed(again, 99.0, 80.0, LATER) is False      # 10% 반등
    assert send_if_needed(DOWN, 90.0, 80.0, LATEST) is False


def test_threshold_flapping_back_to_an_already_sent_situation_is_suppressed(state):
    assert send_if_needed(DOWN_NEAR, 97.0, 95.0, OPEN) is True       # 하락 · 손절선 근접
    assert send_if_needed(NEAR, 97.5, 95.0, LATER) is True           # 하락 풀림 → 그날 첫 '근접' (회복)
    assert send_if_needed(DOWN_NEAR, 97.0, 95.0, LATEST) is False    # 같은 날 같은 격상은 1번만(사용자 결정 12-06)
    assert send_if_needed(NEAR, 97.5, 95.0, LATEST) is False         # 이미 보낸 '근접' 으로 되돌아옴


def test_same_escalation_is_sent_once_a_day_but_a_new_one_immediately(state):
    assert send_if_needed(DOWN, 98.0, None, OPEN) is True            # 손절선 없는 종목도 같은 규칙
    assert send_if_needed(UP, 104.0, None, LATER) is True            # 그날 첫 '상승'
    assert send_if_needed(DOWN, 98.0, None, LATER) is False          # 이미 보낸 '하락' 으로 다시 격상 → 생략
    assert send_if_needed(DOWN_NEAR, 97.0, 95.0, LATEST) is True     # 그날 처음인 격상 → 즉시
    assert send_if_needed(DOWN, 93.0, None, LATEST) is False         # 그날 하락 계열 최저 97 대비 4%
    assert send_if_needed(DOWN, 92.0, None, LATEST) is True          # 97 대비 5% 넘게 → 보냄


VOL = ["VOLUME x3.1 (평균 대비 310%)"]


@pytest.mark.parametrize("symbol,stop", [("TEST1", None), ("TEST1", 50.0), ("TEST3-USD", None)])
def test_deeper_drop_counts_from_the_days_lowest_downside_send_across_other_alerts(state, symbol, stop):
    # 재리뷰 [중요3]: 하락 발송 뒤 거래량 알림이 끼어도 하락 심화는 다시 나가야 한다.
    def send(triggers, close, when):
        if sm.should_send_trigger_alert(symbol, triggers, close, stop, now_utc=when):
            sm.mark_trigger_sent(symbol, triggers, close, stop, now_utc=when)
            return True
        return False
    assert send(DOWN, 94.0, OPEN) is True
    assert send(VOL, 95.2, OPEN) is True             # 그날 첫 거래량 급증
    assert send(DOWN, 94.0, LATER) is False          # 이미 보낸 하락, 더 빠지지 않음
    assert send(DOWN, 80.0, LATER) is True           # 94 대비 5% 넘게 → 보냄
    assert send(VOL, 81.0, LATER) is False
    assert send(DOWN, 78.0, LATEST) is False         # 새 기준 80 대비 2.5%
    assert send(DOWN, 60.0, LATEST) is True


# ── 하락이 깊어지면 같은 상황이어도 다시 (한 방향) ──────────────────────────────
@pytest.mark.parametrize("triggers,stop", [(DOWN, None), (DOWN, 50.0), (NEAR, 76.0), (DOWN_NEAR, 76.0)])
def test_deeper_drop_in_the_same_downside_situation_is_sent(state, triggers, stop):
    assert send_if_needed(triggers, 94.0, stop, OPEN) is True
    assert send_if_needed(triggers, 93.0, stop, LATER) is False      # 1% 더 빠짐 → 생략
    assert send_if_needed(triggers, 89.0, stop, LATER) is True       # 마지막 발송 94 대비 5% 넘게 → 보냄
    assert send_if_needed(triggers, 88.0, stop, LATEST) is False     # 새 기준 89 대비 1% → 생략


@pytest.mark.parametrize("triggers", [DOWN, UP])
def test_rebound_or_rally_does_not_resend(state, triggers):
    assert send_if_needed(triggers, 94.0, None, OPEN) is True
    assert send_if_needed(triggers, 110.0, None, LATER) is False     # 오르는 쪽 가격 변동은 재발송 안 함


# ── 상태 변화는 보낸다 ────────────────────────────────────────────────────────
@pytest.mark.parametrize("first,second", [
    (UP, DOWN), (DOWN, NEAR), (NEAR, DOWN_NEAR), (DOWN, DOWN_NEAR), (UP, NEAR),
])
def test_escalation_is_always_sent(state, first, second):
    assert send_if_needed(first, 100.0, 95.0, OPEN) is True
    assert send_if_needed(second, 100.0, 95.0, LATER) is True


@pytest.mark.parametrize("first,second", [(DOWN_NEAR, DOWN), (NEAR, UP), (DOWN, UP), (UP, ["VOLUME x3.1 (평균 대비 310%)"])])
def test_recovery_or_change_to_a_new_situation_is_sent(state, first, second):
    assert send_if_needed(first, 100.0, 95.0, OPEN) is True
    assert send_if_needed(second, 100.0, 95.0, LATER) is True


def test_stop_level_change_is_sent(state):
    assert send_if_needed(NEAR, 100.0, 95.0, OPEN) is True
    assert send_if_needed(NEAR, 100.0, 95.2, LATER) is False         # 0.5% 이하
    assert send_if_needed(NEAR, 100.0, 97.0, LATEST) is True         # 0.5% 초과


def test_same_situation_is_reminded_once_per_market_day(state):
    assert send_if_needed(NEAR, 100.0, 95.0, OPEN) is True
    assert send_if_needed(NEAR, 100.0, 95.0, LATER) is False
    assert send_if_needed(NEAR, 100.0, 95.0, NEXT_DAY) is True
    assert send_if_needed(NEAR, 100.0, 95.0, utc("2026-12-08T18:10")) is False
    entry = json.loads(state.read_text(encoding="utf-8"))["alert_log"][SYM]
    assert entry["categories_today"] == ["near"]                       # 새 날짜에 초기화


# ── 절대 억제하지 않는 것 ─────────────────────────────────────────────────────
@pytest.mark.parametrize("sell", [BREACH, MISMATCH])
def test_stop_breach_and_mismatch_keep_the_old_rules(state, sell):
    assert send_if_needed(NEAR, 100.0, 95.0, OPEN) is True
    assert send_if_needed(sell, 94.0, 95.0, LATER) is True           # 첫 이탈
    # 이탈이 이어지는 동안 가격이 5% 넘게 더 빠지면 옛 규칙대로 다시 알린다.
    assert send_if_needed(sell, 88.0, 95.0, LATEST) is True
    assert send_if_needed(sell, 88.0, 95.0, LATEST) is False


def test_rebreach_after_returning_to_near_is_sent(state):
    assert send_if_needed(NEAR, 97.0, 95.0, OPEN) is True
    assert send_if_needed(BREACH, 94.0, 95.0, OPEN) is True
    assert send_if_needed(NEAR, 96.0, 95.0, LATER) is True           # 이탈 해소 — 그날 이미 보낸 '근접' 이어도 보냄
    assert send_if_needed(BREACH, 94.5, 95.0, LATEST) is True        # 재이탈은 반드시 다시


# ── 옛 상태 파일·끄기 스위치 ──────────────────────────────────────────────────
def test_old_state_entry_without_dedupe_keys_sends_once_then_dedupes(state):
    legacy = {"positions": {}, "alert_log": {SYM: {
        "date": "2026-12-07", "date_basis": "market-v1", "sent_at": "2026-12-07T14:10+00:00",
        "triggers": DOWN, "close": 90.0, "stop": 80.0}}}
    state.write_text(json.dumps(legacy), encoding="utf-8")
    assert send_if_needed(DOWN, 90.0, 80.0, OPEN) is True
    entry = json.loads(state.read_text(encoding="utf-8"))["alert_log"][SYM]
    assert entry["category"] == "down" and entry["categories_today"] == ["down"]
    assert send_if_needed(DOWN_VOL, 86.0, 80.0, LATER) is False


# ── 켜짐 상태의 시장 날짜 경계 ───────────────────────────────────────────────
@pytest.mark.parametrize("symbol,first,same_day,next_day", [
    ("TEST2.KS", "2026-12-07T00:30", "2026-12-07T06:10", "2026-12-07T15:00"),    # 서울 자정 = 15:00Z
    ("TEST3-USD", "2026-12-07T00:10", "2026-12-07T23:50", "2026-12-08T00:10"),   # 크립토는 UTC 날짜
])
def test_daily_reminder_follows_each_market_date(state, symbol, first, same_day, next_day):
    def send(when):
        if sm.should_send_trigger_alert(symbol, DOWN, 90.0, None, now_utc=utc(when)):
            sm.mark_trigger_sent(symbol, DOWN, 90.0, None, now_utc=utc(when))
            return True
        return False
    assert send(first) is True
    assert send(same_day) is False
    assert send(next_day) is True


def test_entry_with_category_but_without_today_list_still_works(state):
    entry = {"date": "2026-12-07", "date_basis": "market-v1", "sent_at": "2026-12-07T14:10+00:00",
             "triggers": DOWN, "close": 90.0, "stop": None, "category": "down"}
    state.write_text(json.dumps({"positions": {}, "alert_log": {SYM: entry}}), encoding="utf-8")
    assert send_if_needed(DOWN, 90.0, None, OPEN) is False
    assert send_if_needed(UP, 95.0, None, LATER) is True


def test_old_entry_without_downside_key_falls_back_to_its_close_only_when_downside(state):
    entry = {"date": "2026-12-07", "date_basis": "market-v1", "sent_at": "2026-12-07T14:10+00:00",
             "triggers": DOWN, "close": 94.0, "stop": None, "category": "down", "categories_today": ["down"]}
    state.write_text(json.dumps({"positions": {}, "alert_log": {SYM: entry}}), encoding="utf-8")
    assert send_if_needed(DOWN, 92.0, None, OPEN) is False
    assert send_if_needed(DOWN, 89.0, None, LATER) is True
    assert json.loads(state.read_text(encoding="utf-8"))["alert_log"][SYM]["downside_close"] == 89.0


def test_state_validation_accepts_new_keys_and_rejects_broken_ones(state):
    from state_validation import StateValidationError, validate_state
    send_if_needed(DOWN, 90.0, 80.0, OPEN)
    data = json.loads(state.read_text(encoding="utf-8"))
    validate_state(data)
    assert "downside_close" in data["alert_log"][SYM]
    for broken in ({"category": ""}, {"categories_today": "down"}, {"categories_today": [1]},
                   {"downside_close": "x"}):
        bad = json.loads(json.dumps(data))
        bad["alert_log"][SYM].update(broken)
        with pytest.raises(StateValidationError):
            validate_state(bad)


def test_skip_reason_names_only_the_situation(state):
    send_if_needed(DOWN, 90.0, None, OPEN)
    assert send_if_needed(DOWN_VOL, 90.0, None, LATER) is False
    assert sm.last_skip_reason() == "down — 같은 상황 반복"
    assert SYM not in sm.last_skip_reason()


def test_unknown_switch_value_warns_and_stays_on(caplog):
    with caplog.at_level("WARNING", logger="stop_manager"):
        assert sm.describe_alert_dedupe({sm.ALERT_DEDUPE_ENV: "disable"}) == "켜짐"
    assert any(sm.ALERT_DEDUPE_ENV in r.getMessage() for r in caplog.records)
    assert sm.describe_alert_dedupe({sm.ALERT_DEDUPE_ENV: "off"}) == "꺼짐(옛 규칙)"


@pytest.mark.parametrize("value", ["off", "OFF", "0", "false", "no"])
def test_switch_off_restores_the_old_behaviour(state, monkeypatch, value):
    monkeypatch.setenv(sm.ALERT_DEDUPE_ENV, value)
    assert send_if_needed(DOWN, 90.0, 80.0, OPEN) is True
    assert send_if_needed(DOWN_VOL, 90.0, 80.0, LATER) is True       # 옛 규칙: 종류 바뀜 → 재발송
    assert send_if_needed(DOWN_VOL, 84.0, 80.0, LATEST) is True      # 옛 규칙: 가격 5% 넘게 변동


@pytest.mark.parametrize("value", ["", "on", "1"])
def test_switch_is_on_by_default(value):
    assert sm.alert_dedupe_enabled({sm.ALERT_DEDUPE_ENV: value}) is True
    assert sm.alert_dedupe_enabled({}) is True


# ── 분류는 알림 첫 줄과 같아야 한다 (본문은 그대로) ──────────────────────────
KIND = {"mismatch": "손절선 점검", "breach": "손절선 이탈", "down_near": "하락 · 손절선 근접",
        "near": "손절선 근접", "down": "하락", "up": "상승", "volume": "거래량 급증"}


@pytest.mark.parametrize("triggers", [
    DOWN, DOWN_GAP, DOWN_VOL, UP, ["GAP UP +3.2%"], NEAR, DOWN_NEAR, BREACH, MISMATCH,
    ["VOLUME x3.1 (평균 대비 310%)"], BREACH + DOWN, MISMATCH + DOWN, UP + DOWN,
])
def test_category_matches_the_alert_first_line(triggers):
    first = tg.fmt_trigger_alert("TEST1", triggers, 100.0, None).split("\n")[0]
    assert first.split("] ", 1)[1].startswith(KIND[sm.alert_category(triggers)] + " — ")
    assert set(KIND) == set(sm.ALERT_CATEGORIES)
