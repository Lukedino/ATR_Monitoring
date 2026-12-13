"""
포트폴리오 ATR 모니터링 시스템 설정
모든 종목 코드, 임계값, 스케줄링 파라미터를 여기서 관리합니다.
"""
import json
import os
import csv
import io
import math
import re
from dotenv import load_dotenv
from symbol_market import get_trading_market, is_ambiguous_numeric_symbol

load_dotenv()

# ─────────────────────────────────────────────────────────────
# 텔레그램 설정
# ─────────────────────────────────────────────────────────────
TELEGRAM_BOT_TOKEN: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID: str   = os.getenv("TELEGRAM_CHAT_ID", "")

# ─────────────────────────────────────────────────────────────
# 포트폴리오 구성
#
# 우선순위:
#   1) Google Drive (Service Account)
#      환경변수: GOOGLE_SERVICE_ACCOUNT_JSON + GDRIVE_PORTFOLIO_FILE_ID
#      파일 형식: Excel 복사 CSV (계좌, 구분, 종목, Ticker)
#      구분값: 한국 / 코스닥 / 미국 / 크립토 / ETF
#   2) GitHub Secret 'STOCK_LIST' 환경변수 (JSON 문자열, 레거시)
#   3) 로컬 개발용 fallback
# ─────────────────────────────────────────────────────────────

# 로컬 개발용 fallback (테스트 종목만 소수 유지)
_PORTFOLIO_FALLBACK: dict[str, list[str]] = {
    "국내주식": ["005930.KS"],   # 삼성전자
    "해외주식": ["AAPL", "NVDA"],
    "암호화폐": ["BTC-USD"],
    "ETF":      ["SPY"],
}

# Drive에서 읽어온 종목명 (KR_STOCK_NAMES 정의 후 병합)
_kr_names_from_drive: dict[str, str] = {}

# Drive에서 읽어온 계좌 매핑 (symbol → 계좌명 리스트)
_symbol_accounts: dict[str, list[str]] = {}

# Drive에서 읽어온 진입가격 (symbol → 평균 진입가, 복수 계좌면 평균)
_symbol_entry_prices: dict[str, float] = {}

# 구분 컬럼 → yfinance 심볼 suffix 매핑
_CATEGORY_SUFFIX: dict[str, str] = {
    "한국":   ".KS",
    "코스닥": ".KQ",
    "미국":   "",
    "크립토": "-USD",
    "ETF":    "",
}


def _cell_blank(value) -> bool:
    import pandas as pd
    if isinstance(value, str):
        return not value.strip()
    return value is None or bool(pd.isna(value))


_TICKER_CHARS = re.compile(r"[A-Za-z0-9.\-=^]+")


def _cell_text(value, *, identifier=False) -> str:
    if _cell_blank(value):
        return ""
    if not isinstance(value, str):
        raise ValueError("portfolio_cell_invalid")
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError("portfolio_cell_invalid")
    text = value.strip()
    # 티커는 영숫자와 . - = ^ 만 받는다. 조회 URL 경로에 들어가므로 '/', '?', '#', '%' 같은
    # 문자가 같은 호스트의 다른 경로를 부르게 두지 않는다(2026-W50 보안 점검 낮음).
    if identifier and text and not _TICKER_CHARS.fullmatch(text):
        raise ValueError("portfolio_symbol_invalid")
    return text


def _portfolio_headers(columns):
    if any(not isinstance(value, str) or not value.strip() for value in columns):
        raise ValueError("portfolio_header_invalid")
    headers = [_cell_text(value) for value in columns]
    if len({value.casefold() for value in headers}) != len(headers):
        raise ValueError("portfolio_duplicate_header")
    if "구분" not in headers or not ({"Ticker", "종목"} & set(headers)):
        raise ValueError("portfolio_header_missing")
    return headers


def _validate_csv_quoting(text, delimiter):
    """따옴표를 임의로 복구하거나 필드 중간의 따옴표를 묵인하지 않는다."""
    state, index = "start", 0
    while index < len(text):
        char = text[index]
        if state == "quoted":
            if char == '"':
                if index + 1 < len(text) and text[index + 1] == '"':
                    index += 1
                else:
                    state = "closed"
        elif char in (delimiter, "\r", "\n"):
            state = "start"
        elif char == '"' and state == "start":
            state = "quoted"
        elif char == '"' or state == "closed":
            raise ValueError("portfolio_csv_invalid")
        else:
            state = "unquoted"
        index += 1
    if state == "quoted":
        raise ValueError("portfolio_csv_invalid")


def _portfolio_frame_from_bytes(raw, *, excel=False):
    """헤더와 CSV 행 길이를 손실 없이 검사하고 문자열 표를 만든다."""
    import pandas as pd
    if excel:
        # pandas는 Excel 오류 셀을 NaN/빈값으로 바꾸므로 선택 입력과
        # 구분할 수 없어진다. 같은 첫 시트의 원천 오류를 먼저 거절한다.
        import openpyxl
        workbook = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True, keep_links=False)
        try:
            if not workbook.worksheets:
                raise ValueError("portfolio_empty")
            for row in workbook.worksheets[0].iter_rows():
                if any(cell.data_type == "e" for cell in row):
                    raise ValueError("portfolio_excel_cell_error")
        finally:
            workbook.close()
        table = pd.read_excel(io.BytesIO(raw), header=None, dtype=str, keep_default_na=False)
        if table.empty:
            raise ValueError("portfolio_empty")
        headers = _portfolio_headers(list(table.iloc[0]))
        frame = table.iloc[1:].copy()
        frame.columns = headers
        return frame
    try:
        text = raw.decode("utf-8-sig", errors="strict")
        first = text.splitlines()[0] if text else ""
        dialect = csv.Sniffer().sniff(first, delimiters=",;\t|")
        _validate_csv_quoting(text, dialect.delimiter)
        records = list(csv.reader(io.StringIO(text, newline=""), delimiter=dialect.delimiter,
                                  quotechar='"', doublequote=True, strict=True))
    except (UnicodeError, csv.Error):
        raise ValueError("portfolio_csv_invalid") from None
    if not records:
        raise ValueError("portfolio_empty")
    headers = _portfolio_headers(records[0])
    rows = []
    for row in records[1:]:
        if not row:
            continue
        if len(row) != len(headers):
            raise ValueError("portfolio_row_width_invalid")
        if all(_cell_blank(value) for value in row):
            continue
        rows.append(row)
    return pd.DataFrame(rows, columns=headers)


def _entry_price(value):
    if _cell_blank(value):
        return None
    text = _cell_text(value)
    if not re.fullmatch(r"[+-]?(?:(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", text):
        raise ValueError("portfolio_entry_price_invalid")
    price = float(text.replace(",", ""))
    if not math.isfinite(price) or price <= 0:
        raise ValueError("portfolio_entry_price_invalid")
    return price


def _parse_portfolio_df(df) -> dict[str, list[str]]:
    """
    Excel 복사 형식 DataFrame → PORTFOLIO dict.
    컬럼: 계좌, 구분, 종목(종목명), Ticker(종목코드), 거래일, 진입가격
    - Ticker 컬럼 우선 사용 (종목코드: 005930 / AAPL / BTC)
    - Ticker 열 자체가 없을 때만 종목 컬럼 사용 (빈 Ticker를 이름으로 대체하지 않음)
    - 구분 컬럼으로 yfinance suffix 자동 결정
    - 계좌 컬럼 → _symbol_accounts 에 수집
    - 종목명 → _kr_names_from_drive 에 수집 (Ticker 컬럼 사용 시)
    """
    global _kr_names_from_drive, _symbol_accounts, _symbol_entry_prices
    df = df.copy()
    df.columns = _portfolio_headers(list(df.columns))
    names, accounts = {}, {}
    _ep_acc: dict[str, list[float]] = {}
    symbols: list[str] = []
    # 진단 카운터 (총 행 수 vs 유효 / 중복 / 스킵 분류)
    _stat_total      = 0   # 전체 행
    _stat_skipped    = 0   # 완전히 빈 구분행만 제외
    _stat_duplicate  = 0   # 중복 종목 (다계좌 보유)
    for _, row in df.iterrows():
        _stat_total += 1
        if all(_cell_blank(value) for value in row):
            _stat_skipped += 1
            continue
        category = _cell_text(row.get("구분", ""))
        account = _cell_text(row.get("계좌", ""))
        name = _cell_text(row.get("종목", ""))
        if category not in _CATEGORY_SUFFIX:
            raise ValueError("portfolio_category_invalid")

        # Ticker 컬럼 우선 — 없으면 종목 컬럼을 코드로 사용
        ticker_raw = _cell_text(row.get("Ticker", ""), identifier=True)
        ticker = ticker_raw if "Ticker" in df.columns else _cell_text(name, identifier=True)

        if not ticker:
            raise ValueError("portfolio_symbol_invalid")

        # 접미사 중복 방지 + 시트 값 신뢰
        # ① 이미 명시적 접미사(.KS/.KQ/-USD/-USDT)가 붙어 있으면 시트 값 그대로 사용
        #    (예: "086450.KQ" + 구분 "한국" → "086450.KQ.KS" 버그 차단,
        #     KOSDAQ 명시인 경우 시트값을 우선 신뢰)
        # ② 접미사 없으면 구분 컬럼으로 자동 부착
        _t_upper = ticker.upper()
        _existing_suffix = next(
            (s for s in (".KS", ".KQ", "-USDT", "-USD") if _t_upper.endswith(s)),
            None,
        )

        if _existing_suffix:
            if len(ticker) == len(_existing_suffix):
                raise ValueError("portfolio_symbol_invalid")
            symbol = ticker  # 시트가 이미 완성된 yfinance 심볼 → 그대로 사용
        else:
            suffix = _CATEGORY_SUFFIX.get(category, "")
            # KR/코스닥 종목코드는 6자리 zero-padding 보장
            # 시장이 이미 정해진 숫자만 Excel의 .0 표기와 앞자리 0을 복원한다.
            if suffix in (".KS", ".KQ"):
                if is_ambiguous_numeric_symbol(ticker):
                    ticker = ticker.split(".", 1)[0]
                if ticker.isdigit():
                    ticker = ticker.zfill(6)
            symbol = ticker + suffix

        # ETF describes an asset class, not which exchange supplied this code.
        # Reject the entire configured source instead of dropping one holding
        # or guessing .KS/.KQ for a bare numeric code.
        if is_ambiguous_numeric_symbol(symbol):
            raise ValueError("portfolio_symbol_market_required")

        if symbol not in symbols:          # 중복 제거 (순서 유지)
            symbols.append(symbol)
        else:
            _stat_duplicate += 1            # 다계좌 보유 등으로 동일 심볼 재출현

        # 종목명 수집 (Ticker 컬럼이 있을 때만 — 이름 ≠ 코드)
        if ticker_raw and name:
            names[symbol] = name

        # 계좌 매핑 수집 (같은 종목이 여러 계좌에 있으면 모두 기록)
        if account:
            acct_list = accounts.setdefault(symbol, [])
            if account not in acct_list:
                acct_list.append(account)

        # 진입가격 수집 (같은 종목 복수 계좌면 평균)
        ep = _entry_price(row.get("진입가격", ""))
        if ep is not None:
            _ep_acc.setdefault(symbol, []).append(ep)

    # 전체 행 검증 전에는 직전 목록의 이름·계좌·진입가를 변경하지 않는다.
    result = _validated_portfolio({"포트폴리오": symbols})
    entry_prices = {sym: math.fsum(value / len(values) for value in values)
                    for sym, values in _ep_acc.items()}
    _kr_names_from_drive = names
    _symbol_accounts = accounts
    _symbol_entry_prices = entry_prices

    # 진단 로그: 총 행 vs 유효/중복/스킵 분류 → 종목 수 차이 원인 추적
    import logging as _log
    _log.getLogger("config").info(
        "포트폴리오 파싱 결과: 시트 %d행 → 유효 %d종목 (다계좌 중복 %d, 빈행 스킵 %d)",
        _stat_total, len(symbols), _stat_duplicate, _stat_skipped,
    )
    return result


# 구식 .xls(BIFF) 업로드는 openpyxl 로 읽을 수 없다. 받아 놓고 매번 같은 이유로 실패하는 대신
# 무엇을 하면 되는지 담은 고정 오류 코드로 거절한다(민감 정보 없음).
_XLS_UNSUPPORTED = "drive_portfolio_xls_unsupported_convert_to_xlsx"
_drive_portfolio_error = ""


def _load_portfolio_from_drive() -> "dict[str, list[str]] | None":
    """
    Google Drive에서 포트폴리오 파일을 다운로드하여 파싱합니다.
    Google Sheets(xlsx 로 export) / 업로드된 .xlsx / CSV 파일을 지원한다. 구식 .xls 는 거절한다.
    """
    global _drive_portfolio_error
    sa_json = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
    file_id = os.getenv("GDRIVE_PORTFOLIO_FILE_ID", "").strip()
    if not sa_json or not file_id:
        return None
    try:
        from google.oauth2 import service_account
        from googleapiclient.discovery import build

        creds   = service_account.Credentials.from_service_account_info(
            json.loads(sa_json),
            scopes=["https://www.googleapis.com/auth/drive.readonly"],
        )
        service = build("drive", "v3", credentials=creds, cache_discovery=False)

        meta = service.files().get(fileId=file_id, fields="mimeType").execute()
        mime = meta["mimeType"]

        if mime == "application/vnd.google-apps.spreadsheet":
            # Google Sheets → xlsx export. CSV export 는 셀 표시 서식대로 값을 적어
            # 소수 없는 서식의 0.2 가 "0"(전체 거부), 6.5 가 "7" 로 바뀐다. xlsx 는 저장값.
            raw = service.files().export(
                fileId=file_id,
                mimeType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            ).execute()
            df = _portfolio_frame_from_bytes(raw, excel=True)
        elif mime == "application/vnd.ms-excel":
            _drive_portfolio_error = _XLS_UNSUPPORTED
            import logging as _log
            _log.getLogger("config").warning(
                "Drive 포트폴리오가 구식 .xls 형식입니다 — .xlsx 로 저장하거나 Google Sheets 로 변환하세요")
            return None
        elif mime == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet":
            # 업로드된 Excel (.xlsx) → 이진 파일로 읽기
            raw = service.files().get_media(fileId=file_id).execute()
            df = _portfolio_frame_from_bytes(raw, excel=True)
        else:
            # CSV 또는 텍스트 파일
            raw = service.files().get_media(fileId=file_id).execute()
            df = _portfolio_frame_from_bytes(raw)

        import logging as _log
        portfolio = _parse_portfolio_df(df)
        _log.getLogger("config").info("Drive 포트폴리오 로드 성공: %d종목", sum(map(len, portfolio.values())))
        return portfolio

    except Exception as exc:
        import logging as _log
        _log.getLogger("config").warning("Drive 포트폴리오 로드 실패 (%s)", type(exc).__name__)
        return None


def _validated_portfolio(value) -> dict[str, list[str]]:
    """Validate list shape without coercing invalid entries into ticker strings."""
    if not isinstance(value, dict) or not value:
        raise ValueError("portfolio_object_required")
    result = {}
    for group, symbols in value.items():
        if not isinstance(group, str) or not group.strip() or not isinstance(symbols, list):
            raise ValueError("portfolio_group_invalid")
        if any(not isinstance(symbol, str) or not symbol.strip()
               or symbol != symbol.strip() or any(ord(char) < 32 or ord(char) == 127 for char in symbol)
               or not _TICKER_CHARS.fullmatch(symbol)
               for symbol in symbols):
            raise ValueError("portfolio_symbol_invalid")
        if any(is_ambiguous_numeric_symbol(symbol) for symbol in symbols):
            raise ValueError("portfolio_symbol_market_required")
        result[group] = list(symbols)
    if not any(result.values()):
        raise ValueError("portfolio_empty")
    return result


def _portfolio_source(drive_portfolio, stock_list_env: str) -> str:
    """어디서 온 목록으로 도는지. 빈 시트·헤더가 바뀐 시트({"포트폴리오": []})는 '로드됨' 이 아니다 —
    예전에는 dict 가 truthy 라 0종목으로 조용히 성공했다(ATR-05)."""
    if drive_portfolio and any(drive_portfolio.values()):
        return "drive"
    return "stock_list" if stock_list_env else "fallback"


def _unique_portfolio_object(pairs):
    """Reject duplicate JSON groups instead of silently losing earlier symbols."""
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("portfolio_duplicate_group")
        value[key] = item
    return value


def _select_portfolio(drive_portfolio, stock_list_env, *, drive_requested, has_credentials, in_ci,
                      drive_error=""):
    """Return (validated portfolio, actual source, non-sensitive error code).

    A service account alone can belong to state sync; it does not override a
    valid legacy STOCK_LIST. An explicit portfolio file ID always selects Drive.
    Only unconfigured local development keeps the historical demo fallback.
    """
    if drive_requested:
        if not has_credentials:
            return {}, "invalid", "drive_portfolio_configuration_incomplete"
        try:
            return _validated_portfolio(drive_portfolio), "drive", ""
        except ValueError:
            return {}, "invalid", drive_error or "drive_portfolio_unavailable_or_invalid"
    if stock_list_env:
        try:
            parsed = json.loads(stock_list_env, object_pairs_hook=_unique_portfolio_object)
            return _validated_portfolio(parsed), "stock_list", ""
        except (ValueError, TypeError, RecursionError):
            return {}, "invalid", "stock_list_invalid"
    if has_credentials or in_ci:
        return {}, "invalid", "portfolio_source_missing"
    return _validated_portfolio(_PORTFOLIO_FALLBACK), "fallback", ""


_stock_list_env = os.getenv("STOCK_LIST", "")
_has_portfolio_credentials = bool(os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip())
# The credential is shared with state sync. The portfolio ID expresses that
# Drive is the requested source even when its credential is missing.
DRIVE_PORTFOLIO_CONFIGURED: bool = bool(os.getenv("GDRIVE_PORTFOLIO_FILE_ID", "").strip())
_drive_portfolio = _load_portfolio_from_drive() if DRIVE_PORTFOLIO_CONFIGURED and _has_portfolio_credentials else None
PORTFOLIO, PORTFOLIO_SOURCE, PORTFOLIO_ERROR = _select_portfolio(
    _drive_portfolio, _stock_list_env,
    drive_requested=DRIVE_PORTFOLIO_CONFIGURED,
    has_credentials=_has_portfolio_credentials,
    in_ci=os.getenv("GITHUB_ACTIONS", "").strip().lower() == "true",
    drive_error=_drive_portfolio_error,
)
if PORTFOLIO_SOURCE != "drive":
    _kr_names_from_drive.clear()
    _symbol_accounts.clear()
    _symbol_entry_prices.clear()

# 모든 심볼을 플랫 리스트로
ALL_SYMBOLS: list[str] = list(dict.fromkeys(s for symbols in PORTFOLIO.values() for s in symbols))

# 심볼 → 계좌명 리스트 (알람 메시지에서 "대상: 계좌A, 계좌B" 표시용)
SYMBOL_ACCOUNTS: dict[str, list[str]] = _symbol_accounts

# 심볼 → 평균 진입가격 (진입가 대비 ATR 분석용, 미등록 종목은 키 없음)
SYMBOL_ENTRY_PRICES: dict[str, float] = _symbol_entry_prices

# 시장별 심볼 분류 (job_stop_check / daily_report 분리용)
KR_SYMBOLS: list[str] = [
    s for s in ALL_SYMBOLS
    if get_trading_market(s) == "KR"
]
CRYPTO_SYMBOLS: list[str] = [
    s for s in ALL_SYMBOLS
    if get_trading_market(s) == "Crypto"
]
US_SYMBOLS: list[str] = [
    s for s in ALL_SYMBOLS
    if get_trading_market(s) == "US"
]

# ─────────────────────────────────────────────────────────────
# ATR 파라미터
# ─────────────────────────────────────────────────────────────
ATR_PERIOD: int          = 14      # Wilder 표준 14일
LOOKBACK_DAYS: int       = 100     # 데이터 조회 기간 (ATR 안정화용 여유분 포함)
ATR_HISTORY_PERIOD: int  = 20      # 알림 임계값 계산에 사용할 과거 ATR 평균 기간
DATA_GAP_FAIL_AFTER: int = 3       # 이력 부족으로 ATR 계산 불가가 연속 N회째면 실행 실패로 올림(그 전엔 경고만)
DATA_GAP_MAX_HOURS: int  = 3       # …또는 그 연속이 N시간 이상 이어지면 실패(실행 간격이 긴 슬롯 대비)
DATA_GAP_MAX_SYMBOLS: int = 2      # 한 실행의 이력 부족 종목이 N개를 넘으면 유예 없이 전부 실패(대량 장애 은폐 방지)

# ATR 알림 조건
# 현재 ATR이 최근 N일 ATR 평균의 ALERT_MULTIPLIER 배를 초과하면 알림
ATR_ALERT_MULTIPLIER: float = 1.5

# ─────────────────────────────────────────────────────────────
# 시장별 ATR 배수 (Chandelier Exit 기준)
#
# 데이터 분석 근거 (약 2년, 21개 종목 검증):
#   시장별 ATR% 중앙값: KR 3.41% / US 2.32% / Crypto 4.94%
#   실효 Stop 거리 (ATR% × Multiple):
#     KR   2.0× → 6.82%  (1.5× 사용 시 FSR 39.5%로 과도)
#     US   2.0× → 4.64%  (검증 기준)
#     Crypto 2.5× → 12.35% (암호화폐 변동성 반영)
#   ETF는 US 주식과 유사한 변동성 → 2.0× 적용
# ─────────────────────────────────────────────────────────────
ATR_MULTIPLE_BY_MARKET: dict[str, float] = {
    "KR":     2.0,   # 한국 주식 — 분석 결과 1.5×는 FSR 39.5%로 과도, 2.0×로 상향
    "US":     2.0,   # 미국 주식 — 검증값 유지
    "Crypto": 2.5,   # 암호화폐 — 높은 변동성 반영, 유지
    "ETF":    2.0,   # ETF     — US 주식 수준
}

# ATR% 구간별 배수 보정 (시장 baseline 위에 추가 적용)
# 고변동성 종목에는 배수를 줄여 Stop 거리 과도 확장 방지
# 최종 배수 = max(baseline - adjustment, 1.0)
ATR_PCT_ADJUSTMENTS: list[tuple[float, float]] = [
    # (ATR% 하한,  배수 조정값)
    (10.0, -0.5),   # ATR% ≥ 10% → baseline에서 0.5 차감
    (7.0,  -0.25),  # ATR% ≥  7% → baseline에서 0.25 차감
    (0.0,   0.0),   # ATR% <  7% → 조정 없음
]

# ─────────────────────────────────────────────────────────────
# 한국 주식 종목명 매핑
# 이 목록에 없는 종목은 코드 그대로 표시됩니다.
# ─────────────────────────────────────────────────────────────
KR_STOCK_NAMES: dict[str, str] = {
    "005930.KS": "삼성전자",
    "000660.KS": "SK하이닉스",
    "035420.KS": "NAVER",
    "035720.KS": "카카오",
    "005380.KS": "현대차",
    "000270.KS": "기아",
    "051910.KS": "LG화학",
    "006400.KS": "삼성SDI",
    "207940.KS": "삼성바이오",
    "068270.KS": "셀트리온",
    "055550.KS": "신한지주",
    "105560.KS": "KB금융",
    "003550.KS": "LG",
    "066570.KS": "LG전자",
    "028260.KS": "삼성물산",
    "012330.KS": "현대모비스",
    "096770.KS": "SK이노베이션",
    "017670.KS": "SK텔레콤",
    "030200.KS": "KT",
    "034730.KS": "SK",
    "373220.KS": "LG에너지솔루션",
    "000100.KS": "유한양행",
    "035900.KQ": "JYP Ent.",
    "041510.KQ": "에스엠",
    "352820.KS": "하이브",
    # 국내 ETF
    "069500.KS": "KODEX 200",
    "102110.KS": "TIGER 200",
    "114800.KS": "KODEX 인버스",
    "252670.KS": "KODEX 200선물인버스2X",
}
# Drive에서 읽어온 종목명 병합 (Excel 종목 컬럼 → 한글명 직접 등록)
KR_STOCK_NAMES.update(_kr_names_from_drive)


def fmt_price(symbol: str, price: float) -> str:
    """
    시장별 가격 표기 형식 반환.

    .KS/.KQ 심볼 → 57,500원  (정수, 소수점 없음)
    그 외         → $185.43   (달러, 소수점 2자리)
    NaN/None → "N/A"
    """
    import math
    if price is None or (isinstance(price, float) and math.isnan(price)):
        return "N/A"
    sym_upper = symbol.upper()
    if sym_upper.endswith(".KS") or sym_upper.endswith(".KQ"):
        return f"{int(round(price)):,}원"
    return f"${price:,.2f}"


def fmt_symbol(symbol: str) -> str:
    """
    종목 표시명 반환.

    KR 등록 종목: 삼성전자 | 005930.KS
    KR 미등록   : 200710 (KS)   ← .KS suffix 분리
    그 외        : 그대로  (AAPL, BTC-USD, SPY 등)
    """
    name = KR_STOCK_NAMES.get(symbol)
    if name:
        return f"{name} | {symbol}"
    sym_upper = symbol.upper()
    if sym_upper.endswith(".KS"):
        return f"{symbol[:-3]} (KS)"
    if sym_upper.endswith(".KQ"):
        return f"{symbol[:-3]} (KQ)"
    return symbol


# ─────────────────────────────────────────────────────────────
# 시장 분류 헬퍼
# ─────────────────────────────────────────────────────────────

# ETF 심볼 목록 (yfinance 기준)
_ETF_SYMBOLS: frozenset[str] = frozenset({
    "SPY", "QQQ", "IWM", "DIA", "GLD", "SLV", "TLT", "VTI", "VOO",
    "ARKK", "XLF", "XLE", "XLK", "SOXX",
    "069500.KS", "102110.KS", "114800.KS", "252670.KS",  # 국내 ETF
})


def get_market_type(symbol: str) -> str:
    """
    기존 ATR 배수·보고 표시용 분류를 반환합니다.

    ETF 자산 분류는 유지하며, 거래 시장·시간 게이트는 get_trading_market을 사용합니다.

    Returns
    -------
    "KR" | "US" | "Crypto" | "ETF"
    """
    sym_upper = symbol.upper()
    if sym_upper in _ETF_SYMBOLS:
        return "ETF"
    if sym_upper.endswith(".KS") or sym_upper.endswith(".KQ"):
        return "KR"
    if sym_upper.endswith("-USD") or sym_upper.endswith("-USDT"):
        return "Crypto"
    return "US"


def get_atr_multiple(symbol: str, atr_pct: float | None = None) -> float:
    """
    심볼과 현재 ATR%를 기반으로 최종 ATR 배수를 반환합니다.

    Parameters
    ----------
    symbol  : 종목 코드
    atr_pct : 현재 ATR% (None이면 시장 baseline만 적용)

    Returns
    -------
    최종 ATR 배수 (≥ 1.0)
    """
    market   = get_market_type(symbol)
    baseline = ATR_MULTIPLE_BY_MARKET.get(market, 2.0)

    if atr_pct is None:
        return baseline

    # ATR% 구간별 보정
    adjustment = 0.0
    for threshold, adj in ATR_PCT_ADJUSTMENTS:
        if atr_pct >= threshold:
            adjustment = adj
            break

    return max(baseline + adjustment, 1.0)

# ─────────────────────────────────────────────────────────────
# 위험 관리 / 포지션 사이징
# ─────────────────────────────────────────────────────────────
RISK_PER_TRADE_MAX: float = 0.05   # 거래당 위험 상한(5%) — 이보다 큰 값은 오타로 본다


def _risk_setting(name: str, default: float, *, env=None, upper: float | None = None) -> float:
    """빈 값은 기본값. 유한한 양수(상한 이하)가 아니면 고정 코드로 경고하고 기본값을 쓴다.

    GHA 는 Secret 이 없으면 빈 문자열을 넣는다 — 예전 float("") 는 import 단계에서 실행 전체를
    죽였다. 두 값은 지금 계산 경로에서 쓰이지 않으므로 잘못된 값 하나로 손절 감시를 멈추지 않는다.
    값 자체는 로그에 싣지 않는다(공개 저장소). (2026-W50 보안 점검 낮음 config.py:631)
    """
    raw = (os.environ if env is None else env).get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = float(str(raw).strip())
    except ValueError:
        value = float("nan")
    if not math.isfinite(value) or value <= 0 or (upper is not None and value > upper):
        import logging as _log
        _log.getLogger(__name__).warning("risk_setting_invalid: %s — 기본값 사용", name)
        return default
    return value


ACCOUNT_SIZE: float      = _risk_setting("ACCOUNT_SIZE", 10_000_000.0)                          # 원
RISK_PER_TRADE: float    = _risk_setting("RISK_PER_TRADE", 0.01, upper=RISK_PER_TRADE_MAX)      # 1%
STOP_LOSS_ATR_MULT: float = 2.0    # 레거시 호환 유지 (get_atr_multiple() 사용 권장)

# ─────────────────────────────────────────────────────────────
# 스케줄링 (KST 기준 — 로컬 스케줄러용)
# GHA 스케줄은 atr_monitor.yml 참조
# ─────────────────────────────────────────────────────────────
KR_REPORT_TIME: str = "18:00"   # 국내장 마감 후 일일 리포트 (KST)
US_REPORT_TIME: str = "08:00"   # 미국장+크립토 마감 후 일일 리포트 (KST)

# ─────────────────────────────────────────────────────────────
# 차트 설정
# ─────────────────────────────────────────────────────────────
CHART_OUTPUT_DIR: str = "charts"   # 차트 임시 저장 폴더
CHART_LOOKBACK: int   = 60         # 차트에 표시할 최근 N일
