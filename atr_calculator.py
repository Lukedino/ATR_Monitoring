"""
ATR (Average True Range) 계산 모듈

Wilder's Smoothing 방식 (표준 14일 ATR):
  TR_t  = max(High - Low, |High - Close_{t-1}|, |Low - Close_{t-1}|)
  ATR_1 = SMA(TR, period)           ← 첫 번째 ATR은 단순 평균
  ATR_t = (ATR_{t-1} × (period-1) + TR_t) / period

ATR% = ATR / Close × 100  → 자산 간 변동성 비교에 사용

Chandelier Exit (ATR Trailing Stop):
  Stop Level = Highest High(N) - ATR(14) × Multiple
  Stop은 상향만 허용 (Trailing 원칙)
  Multiple은 시장별 + ATR% 구간별 2-레이어 동적 결정
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime

import pandas as pd
import numpy as np

from config import (
    ATR_PERIOD,
    ATR_HISTORY_PERIOD,
    ATR_ALERT_MULTIPLIER,
    get_atr_multiple,
)
from log_masking import public_log_mode
from market_dates import daily_bar_date, market_date
from price_validation import validate_price_frame

# 모듈 로거. 예전엔 선언 없이 logger.warning 을 불러 KR 가격제한폭 가드가 NameError 를 냈다(ATR-01).
logger = logging.getLogger(__name__)

# 등록 Stop 이 현재가의 이 배수를 넘으면 '이탈' 이 아니라 단위 불일치(분할 등)로 본다.
STOP_MISMATCH_RATIO = 1.5


def _validated_price_frame(df: pd.DataFrame, min_rows: int = 1):
    """Compatibility entry point for the shared, pure H/L/C validator."""
    return validate_price_frame(df, min_rows)


def _is_partial_bar(row: pd.Series) -> bool:
    """Close 는 유효한 양수이고 High/Low 만 비어 있는(NaN) 봉인지."""
    high_low = pd.to_numeric(row[["High", "Low"]], errors="coerce").astype(float)
    close = pd.to_numeric(pd.Series([row["Close"]]), errors="coerce").astype(float).iloc[0]
    return bool(high_low.isna().any() and not np.isinf(high_low).any() and
                np.isfinite(close) and close > 0)


def _confirmed_frame(df: pd.DataFrame) -> pd.DataFrame:
    """진행 중인 봉을 뺀 확정 이력을 돌려준다. 원본은 바꾸지 않는다.

    장중에는 공급자의 High/Low 가 아직 갱신되지 않은 상태에서 Close(현재가)가 그 범위를
    벗어날 수 있다. 2026-09-22 실측에서 US 장중(19:30Z) 실행만 5종목이 거절됐고 장 마감
    뒤 세 번의 실행은 진단 없이 전부 성공했다. 같은 실행의 단계 진단도
    `history_normalized...latest.first_observed` 로, 수집 변환이 아니라 원자료의 마지막
    봉에서 이미 어긋나 있음을 가리켰다.

    그래서 모순이 **마지막 행에만** 있으면 그 미확정 봉을 빼고 확정된 이력으로 계산한다.
    과거 행에 모순이 있으면 공급자 자료 오류이므로 잘라내지 않고 기존대로 거절시킨다.
    가격을 고치거나 행을 채워 넣지 않으며, 허용 오차·기간·배수도 그대로다.

    High/Low 만 빈 부분 봉도 같은 규칙이다. KR 개장 전 공급자는 Open/High/Low=0·Close=전일
    종가인 봉을 주고 수집기가 그 0 을 NaN 으로 바꾼다. 2026-09-28 추석 연휴 뒤 이 봉 하나
    때문에 국내 23종목이 전부 거절됐다(00:10Z·18:10Z). ±inf 나 Close 결측은 부분 봉이 아니라
    자료 오류이므로 기존대로 거절한다.
    """
    if not isinstance(df, pd.DataFrame) or len(df) < 2:
        return df
    issue = validate_price_frame(df)[1]
    if not (issue == "inconsistent_prices" or
            (issue == "non_finite_prices" and _is_partial_bar(df.iloc[-1]))):
        return df
    trimmed = df.iloc[:-1]
    return trimmed if validate_price_frame(trimmed)[1] is None else df


def atr_input_issue(df: pd.DataFrame, period: int = ATR_PERIOD,
                    hh_window: int = 20) -> str | None:
    """Return a value-free reason code for an unusable Chandelier input."""
    if (isinstance(period, bool) or not isinstance(period, (int, np.integer)) or period < 1 or
            isinstance(hh_window, bool) or not isinstance(hh_window, (int, np.integer)) or hh_window < 1):
        return "invalid_period"
    return _validated_price_frame(_confirmed_frame(df), max(period, hh_window) + 1)[1]


def _has_current_atr(series: pd.Series, index: pd.Index) -> bool:
    """The last usable ATR must belong to the final supplied bar, not an older one."""
    if series.empty or not series.index.equals(index):
        return False
    try:
        latest = float(series.iloc[-1])
    except (ValueError, TypeError, OverflowError):
        return False
    return bool(np.isfinite(latest) and latest >= 0)


# ─────────────────────────────────────────────────────────────
# True Range
# ─────────────────────────────────────────────────────────────

def calc_true_range(df: pd.DataFrame) -> pd.Series:
    """
    데이터프레임(High, Low, Close 컬럼 필수)에서 True Range 시리즈 반환.
    첫 번째 행은 기존 계산대로 High - Low (이전 종가 없음).
    잘못된 가격 이력은 빈 시리즈로 반환한다.
    """
    prices, issue = _validated_price_frame(df)
    if issue:
        return pd.Series(dtype=float, name="TR")
    high  = prices["High"]
    low   = prices["Low"]
    prev_close = prices["Close"].shift(1)

    tr = pd.concat(
        [
            high - low,
            (high - prev_close).abs(),
            (low  - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)

    # None/object 오염 방지: 모든 값을 numeric으로 강제 변환
    tr = pd.to_numeric(tr, errors="coerce")
    tr.name = "TR"
    return tr


# ─────────────────────────────────────────────────────────────
# ATR (Wilder Smoothing)
# ─────────────────────────────────────────────────────────────

def calc_atr(df: pd.DataFrame, period: int = ATR_PERIOD) -> pd.Series:
    """
    Wilder 스무딩 방식으로 ATR을 계산합니다.

    Parameters
    ----------
    df     : High, Low, Close 컬럼을 포함한 DataFrame
    period : ATR 기간 (기본값 14)

    Returns
    -------
    ATR 시리즈 (이름: "ATR")
    """
    if isinstance(period, bool) or not isinstance(period, (int, np.integer)) or period < 1:
        return pd.Series(dtype=float, name="ATR")
    tr  = calc_true_range(df)
    atr = tr.copy().astype(float)

    # 첫 ATR: 초기 period 개 TR의 단순 평균
    first_valid = tr.first_valid_index()
    if first_valid is None:
        return pd.Series(dtype=float, name="ATR")

    loc_start = tr.index.get_loc(first_valid)
    init_end  = loc_start + period

    if init_end > len(tr):
        return pd.Series(dtype=float, name="ATR")

    # period 이전은 NaN
    atr.iloc[: init_end] = np.nan
    atr.iloc[init_end - 1] = tr.iloc[loc_start:init_end].mean()

    # Wilder 점화식
    for i in range(init_end, len(tr)):
        atr.iloc[i] = (atr.iloc[i - 1] * (period - 1) + tr.iloc[i]) / period

    if not np.isfinite(atr.iloc[init_end - 1:].to_numpy()).all():
        return pd.Series(dtype=float, name="ATR")
    atr.name = "ATR"
    return atr


# ─────────────────────────────────────────────────────────────
# ATR% (정규화 변동성)
# ─────────────────────────────────────────────────────────────

def calc_atr_pct(df: pd.DataFrame, period: int = ATR_PERIOD) -> pd.Series:
    """ATR을 종가로 나눈 백분율 (자산 간 비교용)."""
    atr  = calc_atr(df, period)
    if not isinstance(df, pd.DataFrame) or not _has_current_atr(atr, df.index):
        return pd.Series(dtype=float, name="ATR%")
    pct  = (atr / pd.to_numeric(df["Close"], errors="raise")) * 100
    if not np.isfinite(pct.iloc[period - 1:].to_numpy()).all():
        return pd.Series(dtype=float, name="ATR%")
    pct.name = "ATR%"
    return pct


# ─────────────────────────────────────────────────────────────
# 알림 조건 평가
# ─────────────────────────────────────────────────────────────

def is_atr_spike(
    atr_series: pd.Series,
    history_period: int    = ATR_HISTORY_PERIOD,
    multiplier: float      = ATR_ALERT_MULTIPLIER,
) -> bool:
    """
    최신 ATR이 최근 history_period일 평균 ATR의 multiplier 배를 초과하면 True.

    Parameters
    ----------
    atr_series    : calc_atr() 결과 시리즈
    history_period: 평균 계산에 사용할 과거 기간 수
    multiplier    : 스파이크 판단 배수 (기본 1.5)
    """
    if len(atr_series) < history_period + 1:
        return False
    try:
        recent = pd.to_numeric(atr_series.iloc[-(history_period + 1):], errors="raise")
        if not np.isfinite(recent.to_numpy(dtype=float)).all() or (recent < 0).any():
            return False
    except (TypeError, ValueError, OverflowError):
        return False
    current_atr  = recent.iloc[-1]
    avg_atr      = recent.iloc[:-1].mean()
    return current_atr > avg_atr * multiplier


# ─────────────────────────────────────────────────────────────
# Chandelier Exit (ATR Trailing Stop)
# ─────────────────────────────────────────────────────────────

@dataclass
class ChandelierResult:
    symbol:          str
    highest_high:    float   # 관찰 기간 최고가
    atr:             float   # 현재 ATR(14) 절대값
    atr_pct:         float   # ATR%
    multiple:        float   # 적용된 ATR 배수 (시장별 + ATR% 구간 보정)
    stop_level:      float   # Chandelier Stop = Highest High - ATR × Multiple
    current_close:   float   # 현재 종가
    dist_to_stop_pct: float  # 현재가-Stop 거리 (%)
    market:          str     # 시장 유형 (KR/US/Crypto/ETF)
    ema_21:          float   = float("nan")  # 21일 EMA (Stop 이탈 시 대체 기준선)

    @property
    def is_breached(self) -> bool:
        """Stop이 현재가보다 높음 (Chandelier Exit 이미 이탈 상태)."""
        return self.stop_level > self.current_close

    @property
    def is_near_stop(self) -> bool:
        """현재가가 Stop의 5% 이내이거나 이미 이탈한 경우 True."""
        return self.is_breached or (0 < self.dist_to_stop_pct <= 5.0)

    def summary_line(self) -> str:
        near = " [STOP NEAR!]" if self.is_near_stop else ""
        return (
            f"{self.symbol:<14} HH={self.highest_high:,.2f}  "
            f"ATR={self.atr:.2f}({self.atr_pct:.1f}%)  "
            f"x{self.multiple}  Stop={self.stop_level:,.2f}  "
            f"Dist={self.dist_to_stop_pct:.1f}%{near}"
        )


def calc_chandelier_stop(
    symbol: str,
    df: pd.DataFrame,
    period: int = ATR_PERIOD,
    hh_window: int = 20,
) -> ChandelierResult | None:
    """
    Chandelier Exit Stop Level을 계산합니다.

    Stop Level = Highest High(hh_window) - ATR(period) × Multiple
    Multiple은 시장 유형과 ATR%에 따라 자동 결정됩니다.

    Parameters
    ----------
    symbol    : 종목 코드 (시장 분류 및 배수 결정에 사용)
    df        : High, Low, Close 컬럼 포함 DataFrame
    period    : ATR 계산 기간 (기본 14)
    hh_window : Highest High 관찰 기간 (기본 20일)

    Returns
    -------
    ChandelierResult 또는 None (데이터 부족 시)
    """
    if atr_input_issue(df, period, hh_window):
        return None

    # 진행 중인 봉이 있으면 확정된 이력으로 ATR·Highest High·EMA 를 계산한다.
    frame = _confirmed_frame(df)
    atr_series  = calc_atr(frame, period)
    atr_pct_ser = calc_atr_pct(frame, period)

    if not _has_current_atr(atr_series, frame.index) or not _has_current_atr(atr_pct_ser, frame.index):
        return None

    prices, _ = _validated_price_frame(frame)
    current_atr   = float(atr_series.iloc[-1])
    current_pct   = float(atr_pct_ser.iloc[-1])
    # 현재가만은 원본의 마지막 행이다. 확정 이력으로 물러나면 Stop 거리를 옛 종가로 재게 되고
    # 그 사이 하락한 종목의 이탈을 놓친다.
    current_close = float(df["Close"].iloc[-1])
    highest_high  = float(prices["High"].iloc[-hh_window:].max())

    # 21일 EMA (Stop 이탈 종목의 대체 기준선)
    ema_21 = float(prices["Close"].ewm(span=21, adjust=False).mean().iloc[-1])

    # 시장별 + ATR% 구간 보정 배수
    multiple   = get_atr_multiple(symbol, current_pct)
    stop_level = highest_high - current_atr * multiple
    dist_pct   = (current_close - stop_level) / current_close * 100
    if not all(np.isfinite(value) for value in (current_atr, current_pct, current_close,
                                               highest_high, ema_21, multiple, stop_level, dist_pct)):
        return None

    from config import get_market_type
    return ChandelierResult(
        symbol           = symbol,
        highest_high     = round(highest_high,  4),
        atr              = round(current_atr,   4),
        atr_pct          = round(current_pct,   2),
        multiple         = multiple,
        stop_level       = round(stop_level,    4),
        current_close    = round(current_close, 4),
        dist_to_stop_pct = round(dist_pct,      2),
        market           = get_market_type(symbol),
        ema_21           = round(ema_21,         4),
    )


def should_update_stop(new_stop: float, current_stop: float) -> bool:
    """
    Trailing Stop 갱신 여부 판단.
    Stop은 상향만 허용 (하향 불가 — Trailing 원칙).
    """
    return new_stop > current_stop


# ─────────────────────────────────────────────────────────────
# 즉각 갱신 트리거 감지
# ─────────────────────────────────────────────────────────────

@dataclass
class TriggerResult:
    symbol:   str
    triggers: list[str]

    @property
    def has_trigger(self) -> bool:
        return len(self.triggers) > 0


def check_immediate_triggers(
    symbol: str,
    df: pd.DataFrame,
    current_stop: float | None = None,
    *,
    now_utc: datetime | None = None,
) -> TriggerResult:
    """
    즉각 대응이 필요한 6가지 트리거 조건을 감지합니다.

    트리거 조건:
      1. 당일 +5% 이상 급등   → Highest High 대폭 갱신
      2. 거래량 20일 평균 300% → 변동성 급증 전조
      3. 갭 상승 +3% 이상     → ATR 급등 선행 신호
      4. 현재가 Stop 5% 이내  → 손절 직전
      5. 당일 -5% 이상 급락   → 손실 확대 경보
      6. 갭 하락 -3% 이상     → Stop 즉시 이탈 위험

    Parameters
    ----------
    symbol       : 종목 코드
    df           : OHLCV DataFrame
    current_stop : 현재 설정된 Stop Level (None이면 트리거 4 생략)
    now_utc      : 시간대가 있는 기준 시각 (None이면 현재 UTC 시각)
    """
    triggers: list[str] = []

    if len(df) < 21:
        return TriggerResult(symbol=symbol, triggers=triggers)

    latest = df.iloc[-1]
    prev   = df.iloc[-2]

    # 일봉 인덱스는 거래일 라벨이다. 호스트 날짜나 인덱스의 UTC 변환 날짜가
    # 아니라 해당 시장의 오늘과 비교하며, 해석 불가/과거/미래 봉은 제외한다.
    latest_date = daily_bar_date(latest.name)
    if latest_date is None or latest_date != market_date(symbol, now_utc):
        return TriggerResult(symbol=symbol, triggers=triggers)

    # prev["Close"] 유효성 검증: 0이면 daily_chg 계산 불가 → 데이터 오류
    if prev["Close"] <= 0:
        if public_log_mode():
            logger.warning("%s: 전일 종가 비정상값 → 트리거 체크 건너뜀", symbol)
        else:
            logger.warning("%s: prev Close=%.4f 비정상값 → 트리거 체크 건너뜀", symbol, prev["Close"])
        return TriggerResult(symbol=symbol, triggers=triggers)

    # 트리거 1: 당일 급등 +5%
    daily_chg = (latest["Close"] - prev["Close"]) / prev["Close"] * 100

    # KR 가격제한폭 검증: ±30% 초과는 데이터 오류 (야후 조정 왜곡 등)
    # 실제 거래는 ±30% 이내이므로 이를 벗어나면 오발령 차단
    _is_kr_sym = symbol.upper().endswith((".KS", ".KQ"))
    if _is_kr_sym and abs(daily_chg) > 32.0:
        # 공개 로그에는 변동률과 시장 이름을 싣지 않는다(2026-12-13 보안 점검 M1).
        if public_log_mode():
            logger.warning("%s: 일간 변동 한도 초과 — 데이터 오류로 판단하여 트리거 건너뜀", symbol)
        else:
            logger.warning(
                "%s: daily_chg=%.1f%% — KR 가격제한폭(±30%%) 초과, 데이터 오류로 판단하여 트리거 건너뜀",
                symbol, daily_chg,
            )
        return TriggerResult(symbol=symbol, triggers=triggers)

    if daily_chg >= 5.0:
        triggers.append(f"SURGE +{daily_chg:.1f}% (Highest High 갱신)")

    # 트리거 2: 거래량 급증 300%
    if "Volume" in df.columns and prev["Volume"] > 0:
        avg_vol = df["Volume"].iloc[-21:-1].mean()
        vol_ratio = latest["Volume"] / avg_vol * 100 if avg_vol > 0 else 0
        if vol_ratio >= 300:
            triggers.append(f"VOLUME x{vol_ratio/100:.1f} (평균 대비 {vol_ratio:.0f}%)")

    # 트리거 3 & 6: 갭 상승/하락
    # Open=0 또는 NaN이면 갭 계산 불가 (장 개시 전 부분 데이터 방어)
    # KR 장 개장 전(UTC 23시대) yfinance가 Open=0인 부분 행을 반환하여
    # gap_pct = (0 - prev_close) / prev_close = -100% 오발령이 발생하므로 명시적으로 차단
    _open_val = latest["Open"]
    _open_valid = pd.notna(_open_val) and float(_open_val) > 0
    gap_pct = float("nan")
    if _open_valid:
        gap_pct = (float(_open_val) - float(prev["Close"])) / float(prev["Close"]) * 100

    if _open_valid and gap_pct >= 3.0:
        triggers.append(f"GAP UP +{gap_pct:.1f}%")

    # 트리거 4: 등록 Stop 대비 위치 — 근접(5% 이내) / 이탈(Stop 이하) / 불일치(Stop 이 현재가보다 터무니없이 높음)
    # 예전에는 `0 < dist <= 5` 만 봐서 종가가 Stop **아래**로 내려가면 아무것도 붙지 않았다. 전날 '근접' 알림을
    # 받은 종목이 다음 날 -5% 미만 하락으로 Stop 을 깨면 정작 이탈 당일이 무음이었다(2026-09-19 검토 ATR-06).
    if current_stop is not None and current_stop > 0:
        close_now = float(latest["Close"])
        dist = (close_now - current_stop) / close_now * 100
        if current_stop > close_now * STOP_MISMATCH_RATIO:
            # 액면분할 뒤 조정 시세와 옛 Stop 처럼 단위가 어긋난 경우. '이탈' 로 울리면 거짓 경보이고,
            # 그대로 두면 Stop 갱신(new > current)도 영영 일어나지 않는다 — 재등록이 필요하다.
            triggers.append(
                f"STOP MISMATCH 등록 Stop 이 현재가의 {current_stop / close_now:.1f}배 "
                f"(Stop={current_stop:,.2f}) — 분할·데이터 점검 후 재등록 필요")
        elif dist <= 0:
            triggers.append(f"STOP BREACH {abs(dist):.1f}% 하회 (Stop={current_stop:,.2f}) — 손절선 이탈")
        elif dist <= 5.0:
            triggers.append(f"STOP NEAR {dist:.1f}% (Stop={current_stop:,.2f})")

    # 트리거 5: 당일 급락 -5%
    if daily_chg <= -5.0:
        triggers.append(f"SURGE DOWN {daily_chg:.1f}% (손실 확대 경보)")

    # 트리거 6: 갭 하락 -3%
    if _open_valid and gap_pct <= -3.0:
        triggers.append(f"GAP DOWN {gap_pct:.1f}% (Stop 즉시 이탈 위험)")

    return TriggerResult(symbol=symbol, triggers=triggers)


# ─────────────────────────────────────────────────────────────
# 포트폴리오 전체 ATR 요약
# ─────────────────────────────────────────────────────────────

def summarize_portfolio_atr(
    ohlcv_map: dict[str, pd.DataFrame],
    period: int = ATR_PERIOD,
) -> pd.DataFrame:
    """
    {symbol: OHLCV_df} 딕셔너리를 받아 포트폴리오 ATR 요약 DataFrame 반환.

    Returns
    -------
    columns: Symbol, Market, Close, ATR, ATR%, ATR_Avg20, Spike,
             Multiple, HighestHigh, StopLevel, DistToStop%
    """
    import logging as _log
    _logger = _log.getLogger(__name__)

    rows: list[dict] = []
    for symbol, df in ohlcv_map.items():
        if atr_input_issue(df, period):
            continue

        try:
            # Stop 계산과 같은 확정 봉 계약. 원본으로 계산하면 미확정 마지막 봉 종목이 요약에서 빠진다.
            frame       = _confirmed_frame(df)
            atr_series  = calc_atr(frame, period)
            atr_pct_ser = calc_atr_pct(frame, period)

            if not _has_current_atr(atr_series, frame.index) or not _has_current_atr(atr_pct_ser, frame.index):
                continue
            latest_close   = float(df["Close"].iloc[-1])
            latest_atr     = float(atr_series.iloc[-1])
            latest_atr_pct = float(atr_pct_ser.iloc[-1])

            valid_atr  = atr_series.dropna()
            atr_avg20  = valid_atr.iloc[-ATR_HISTORY_PERIOD:].mean() if len(valid_atr) >= ATR_HISTORY_PERIOD else float("nan")
            spike_flag = is_atr_spike(atr_series)

            # Chandelier Exit
            chandelier = calc_chandelier_stop(symbol, df, period)
            if chandelier is None:
                continue
            multiple    = chandelier.multiple       if chandelier else float("nan")
            hh          = chandelier.highest_high   if chandelier else float("nan")
            stop_level  = chandelier.stop_level     if chandelier else float("nan")
            dist_pct    = chandelier.dist_to_stop_pct if chandelier else float("nan")
            market      = chandelier.market         if chandelier else "?"

            rows.append(
                {
                    "Symbol":      symbol,
                    "Market":      market,
                    "Close":       round(latest_close,  4),
                    "ATR":         round(latest_atr,     4) if not pd.isna(latest_atr)     else float("nan"),
                    "ATR%":        round(latest_atr_pct, 2) if not pd.isna(latest_atr_pct) else float("nan"),
                    "ATR_Avg20":   round(atr_avg20,      4) if not pd.isna(atr_avg20)      else float("nan"),
                    "Spike":       spike_flag,
                    "Multiple":    multiple,
                    "HighestHigh": round(hh,             4) if not pd.isna(hh) else float("nan"),
                    "StopLevel":   round(stop_level,     4) if not pd.isna(stop_level) else float("nan"),
                    "DistToStop%": round(dist_pct,       2) if not pd.isna(dist_pct) else float("nan"),
                }
            )
        except Exception as exc:
            _logger.warning("ATR 계산 건너뜀 (%s): %s", symbol, type(exc).__name__)

    summary = pd.DataFrame(rows)
    if not summary.empty:
        summary.sort_values("ATR%", ascending=False, inplace=True)
        summary.reset_index(drop=True, inplace=True)
    return summary
