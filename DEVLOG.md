# Portfolio ATR Monitor — 개발 로그

## 2026-12-06 — 즉각 대응 알림은 상황이 바뀔 때만, 같은 상황은 시장 날짜마다 1회

2026-11-22~12-06 텔레그램 내보내기 실측(건수만): ATR 봇 하루 약 90건, 그중 즉각 대응 차트 사진 726건/15일(하루 ~48건, 알림 1건 = 본문 + 사진 2통), 같은 종목이 2주에 14~31회. 원인은 `should_send_trigger_alert` 가 같은 날에도 ② 트리거 **문자열 종류**가 바뀌면(VOLUME 이 붙었다 떨어짐, -5% 문턱 들락날락, GAP DOWN 추가) ④ 현재가가 5% 넘게 움직이면 매번 다시 보낸 것 — 알림의 상황(첫 줄 "하락"·"상승"·"손절선 근접")은 그대로인데 실행마다 재발송됐다. 이제 알림 첫 줄과 같은 순서로 분류한 상황(`alert_category`)으로 판단한다: 이력 없음·`category` 키 없는 옛 기록 → 보냄, 새 시장 날짜 → 보냄(하루 1회 재알림), Stop 0.5% 초과 변동 → 보냄, 더 심한 상황으로 격상 → 항상 보냄, 완화·다른 상황 → 그날 처음인 상황이면 보냄(회복), 이미 보낸 상황으로 되돌아온 것과 같은 상황 반복 → 생략. 손절선 이탈·손절선 점검(MISMATCH)은 매도·조치 알림이라 옛 규칙 그대로다. alert_log 항목에 `category`·`categories_today` 를 더하고(없으면 보냄 — 하위 호환), 메시지 본문·배치는 건드리지 않았다. 끄기 스위치: 저장소 변수 `ATR_ALERT_DEDUPE=off` → 옛 규칙. 새 테스트 40건, 오프라인 러너 전체 1489 passed · 5 skipped.

같은 날 Fable 리뷰 반영(수정 후 병합): ① 하락 계열(하락·근접·하락·근접)끼리는 마지막 발송 종가보다 5% 넘게 더 빠지면 같은 상황이어도 다시 보낸다(한 방향 — 반등·상승은 재발송 없음, 손절선 없는 종목·크립토의 종일 하락 무음 방지) ② 직전 발송이 손절선 이탈·점검이면 그 뒤 상황 변화는 항상 보낸다 — 근접 복귀가 기록돼야 재이탈이 옛 규칙의 '종류 바뀜' 으로 다시 나간다 ③ 사용자 결정: 같은 날 같은 격상은 1번만(그날 처음 그 상황이면 즉시, 되돌아갔다 다시 가는 같은 격상은 생략, 이탈·점검은 항상 즉시) — 심각도 비교는 없앴다. 실행 시작에 스위치 상태 한 줄, 생략 사유(상황 이름만) 로그, 알 수 없는 스위치 값 경고. 켜짐 상태 KR·크립토 날짜 경계·손절선 None·새 키 검증 테스트 추가. 관련 테스트 파일만 실행(269 passed) — 23:30 전 ML 파이프라인 때문에 전체 러너는 돌리지 않았다.

재리뷰 [중요3] 반영: 하락 심화 기준을 '직전 발송 종가' 에서 그날 하락 계열로 보낸 **최저 종가**(alert_log `downside_close`, 그날만 유지)로 바꿨다 — 하락 발송 뒤 거래량·상승 알림이 끼면 직전 발송이 하락 계열이 아니어서 이후 하락 심화가 무음이던 구멍. 키 없는 옛 기록은 직전 발송이 하락 계열일 때만 그 종가를 쓴다.

## 2026-11-21 — 종목 하나의 일시적 이력 부족은 3회 또는 3시간까지만 유예

2026-11-19 06:00Z~11-20 00:30Z 실행 16회가 전부 종료코드 1 이었다. 크립토 1종목의 이력이 야후에서 짧게 와 `calc_chandelier_stop` 이 None → "종목 처리 실패 1/82" 가 매번 났고, 다음 날 코드 변경 없이 회복됐다(야후 일시 장애 추정). 이제 `job_stop_check` 에서 None 의 원인이 `insufficient_history` 일 때만 상태 파일 새 섹션 `data_gaps`(`{symbol: {count, since}}`)에 종목별 **연속** 기록을 남기고, 연속 `DATA_GAP_FAIL_AFTER`(3)회 또는 연속 시작부터 `DATA_GAP_MAX_HOURS`(3)시간 중 **먼저 닿는 쪽**부터 예전처럼 실패로 올린다 — 그 전에는 경고 로그만. 무경보 구간은 유예는 연속 시작 후 3시간 안의 실행까지이고 첫 경보는 그 뒤 첫 실행에 나간다 — 현 스케줄 기준 최대 약 6시간(주말 크립토 슬롯은 6시간 뒤 둘째 실행에서 바로 실패, 평일 00:10Z→06:00Z 구간은 5시간 50분). 하루짜리 장애는 여전히 대부분의 실행이 실패로 남는다(짧은 공백만 거른다). 한 실행에 이력 부족 종목이 `DATA_GAP_MAX_SYMBOLS`(2)개를 넘으면 종목 하나의 일시 공백이 아니라 대량 장애로 보고 유예 없이 전부 즉시 실패다(이때도 연속 기록은 갱신해, 장애가 줄어 하나만 남았을 때 그 종목의 연속이 이어진다). 계산에 성공하면 항목을 지우고, 이번 실행 대상이 아니거나 시세 자체가 없던 종목은 건드리지 않으며, 감시 목록(`ALL_SYMBOLS`)에 없는 항목은 정리한다. 가격 모순·결측 등 다른 None 원인과 예외는 그대로 즉시 실패다. 기록은 루프 뒤 `stop_manager.record_data_gaps` 한 번(기존 `_load_raw`/`_save_raw`·잠금·원자적 쓰기, 바뀐 게 없으면 쓰지 않음)이고, 저장이 실패하면 너그럽게 넘기지 않고 공백 종목을 전부 실패로 본다. `validate_state` 가 섹션을 검증(count 양의 정수·since 타임스탬프)하고 섹션 없는 옛 상태는 그대로 통과한다. 상태에만 남은 `data_gaps` 심볼도 GHA 마스크에 등록한다. 테스트 1396 → 1428.

## 2026-09-22 — 관리 후보 보존·입력 검증·로컬 실패 결과

관리 옵션은 포트폴리오/시세 import 전에 분기한다. 명시 local/drive 모드와 replace/recovery를 추가하고, 미게시·미확정 후보는 비공개 저널에 보존한다. 다음 Drive pull이 로컬 관리 변경을 지우지 못하게 막으며 원격 후보 확인 후에만 로컬을 승격한다. 현재 계약과 복구 명령은 `docs/management-and-local-outcomes.md`에 정리했다.

CSV/XLSX 전체 행·헤더·진입가를 검증한 뒤 메타데이터를 반영한다. Excel 오류 셀을 빈 선택 입력으로 받아들이지 않는다. 일반 Telegram은 HTTP200+JSON ok=true를 확인하고, 로컬 필수 작업 실패는 종료1로 전달한다. 개별 예약 작업 실패 뒤에도 기존 예약을 계속한다. GHA에서 관리 인자를 운영 작업으로 오인해 실행하지 않는다.

독립 반례 검토와 전이 제약 연결 후 Windows Python3.12.8 전체 합성 **1251 통과·1 OS 제외**, 실제 OS 잠금 **5 통과(9합성 workers)**, 예상 밖 guard0. 직접 제품10핀은 유지하고 `constraints.txt`로 전이를 고정했으며 Python3.11/3.12·Windows/Linux의 운영/시험 8개 resolver 조합을 대조했다. 표적 검사 건수는 중첩되므로 더하지 않는다. 이 검사는 실제 포트폴리오·Drive·Telegram·운영 실행이나 알림/상태의 분산 원자성을 검증한 결과가 아니다. 정확한 반영 HEAD의 원격 CI 결과는 후속 검증 기록과 구분한다.

## 프로젝트 개요

포트폴리오 종목의 ATR(Average True Range) 기반 Trailing Stop을 자동 모니터링하고
텔레그램 알림을 전송하는 시스템.

- **레포**: https://github.com/Lukedino/ATR_Monitoring (public, main 브랜치)
- **운영 방식**: GitHub Actions 완전 자동 운영 (서버 불필요)
- **기술 스택**: yfinance + pandas + matplotlib + Telegram Bot API (requests)
- **포트폴리오 소스**: Google Drive (Portfolio.xlsx) 또는 STOCK_LIST 환경변수 fallback

---

## 2026-09-21 — 종가 요약: 시장별 범위 복구 + 이탈·근접 전 종목 나열

**회귀**: "KR 종가 요약" 에 미국 종목이 섞여 전 종목 수로 나갔다. 09-15 `4ba6af5` 에서
stop_check 을 창과 분리해 전 종목으로 돌리면서, 요약이 그 전 종목 결과를 그대로 받았다 — 그 전에는
`job_stop_check(_WINDOW_SYMBOLS[market])` 결과를 받아 자연히 시장별이었고, 분리 후 `_WINDOW_SYMBOLS` 는 사용처 없이 남아 있었다.
- `_send_daily_brief` 가 `_BRIEF_SCOPE[window.market]` 의 제목·종목으로 Chandelier·시세·Stop 갱신을 골라 센다. KR = .KS/.KQ → "KR 종가 요약", US = 그 외(ETF 포함) + 크립토 → **"US/크립토 종가 요약"**.
- 크립토는 전용 종가 창이 없어 09-15 이전에는 어느 요약에도 없었다. 소유자 요청으로 주간 리포트와 같은 묶음(미국/크립토)에 붙였다 — 평일 us_close 에만 나가므로 주말에는 크립토 요약이 없다. 보유가 정확히 한 요약에만 들어가는지, 종가 창마다 범위가 정의돼 있는지를 테스트로 고정.
- 기준일도 그 시장 종목끼리 다시 구한다 — 전 종목 최빈값은 미국 거래일일 수 있다. `StopCheckResult.data_date` 제거, `updated_count` → `updated_symbols`.

**소유자 결정**: 이탈·근접 종목 이름을 5개로 접던 상한(`BRIEF_NAME_LIMIT`) 제거 — "… 외 28개" 로는 어느 종목을 손봐야 하는지 알 수 없다.
여유 종목은 계속 개수만. 길어지면 `send_long_message` 가 나눠 보내고, 이제 한 조각이라도 실패하면 `False` 를 돌려줘 창이 완료로 적히지 않는다. 테스트 157 → 164.

## 2026-09-20 — 등록 Stop 이탈 알림 추가 (소유자 결정)

예전 트리거 4 는 `0 < dist <= 5%`(근접)만 봤다. 종가가 등록 Stop **아래**면 아무것도 붙지 않아, 전날 "근접" 을 받은 종목이
다음 날 -5% 미만 하락으로 Stop 을 깨면 이탈 당일이 무음이었다(급락 -5%·갭 -3% 트리거에 걸릴 때만 알림).
- `STOP BREACH` — 종가 ≤ 등록 Stop. 안내: 증권사 지정가 체결 여부 확인, 미체결이면 손절 실행. 날짜가 바뀌면 다시 알리므로 Stop 아래에 머무는 동안 하루 한 번 상기된다.
- `STOP MISMATCH` — 등록 Stop 이 현재가의 1.5배 초과(`STOP_MISMATCH_RATIO`). 액면분할 뒤 조정 시세와 옛 Stop 처럼 단위가 어긋난 경우로, 이탈이 아니라 **재등록 안내**를 보낸다. 이 상태에서는 Stop 갱신(new > current)도 일어나지 않는다.
- 중복 판정(`stop_manager._types`)이 `STOP` 한 단어로 묶던 것을 두 단어(`STOP NEAR`·`STOP BREACH`·`STOP MISMATCH`)로 나눠, 같은 날 근접 → 이탈 전환을 다시 알린다.
- 남은 것: 종가 요약·주간 리포트의 "이탈/근접" 표기는 아직 매번 새로 계산한 Chandelier 기준이다(등록 Stop 미반영). 테스트 146 → 157.

## 2026-09-20 — "실패했는데 초록색" 경로 차단

2026-09-19 심층 검토에서 손절 감시의 실패가 로그 한 줄 + 종료코드 0 으로 끝나는 경로가 여러 겹 확인됐다.
디스패처는 "실행이 시작됐다" 만 보므로 이런 실패는 밖에서 구별되지 않았다.

| 문제 | 수정 |
|---|---|
| `atr_calculator.py` 가 선언 없이 `logger.warning` 을 불러 KR 가격제한폭(±32%) 가드가 `NameError` — 코스닥은 `auto_adjust=False` 라 액면분할·권리락 당일에 정확히 이 분기를 탄다 | 모듈 로거 선언 |
| 종목 루프에 종목 단위 `try` 가 없어 한 종목의 예외가 뒤 종목 전부를 멈추고, 그 예외는 호출자에서 로그 한 줄로 삼켜짐 | 종목별 격리. 실패 종목 수를 모아 실행 끝에 알림 |
| 텔레그램 전송 반환값을 안 보고 `mark_trigger_sent` — 전송 실패 뒤 텔레그램이 회복돼도 "중복" 이라며 건너뜀 | 전송 성공 시에만 기록 (`job_stop_check`·`job_trigger_check`) |
| `update_stop` 이 저장을 먼저 해, 전송 실패 시 "지정가 갱신 필요" 알림이 영구 유실(`new == current`) | `update_stop(commit=False)` 로 판정 → 전송 성공 → 저장 |
| 차트 생성이 전송과 기록 사이에 있어 차트 버그 하나가 기록을 막음 | 차트는 기록 뒤, 실패해도 계속 |
| 종가 요약 전송 실패에도 창을 완료로 기록 | 전송 실패는 예외 → 창 미완료 → 다음 실행이 재시도 |
| 시세 수집이 전멸·반토막이어도 "트리거 없음" 으로 성공. 0종목 종가 요약까지 나감 | 수집률 80% 미만이면 실패 처리(받은 종목은 먼저 처리) |
| Drive 포트폴리오 로드 실패·빈 시트·헤더 변경 시 조용히 예시 종목/0종목으로 진행 | GitHub Actions 에서는 알림 후 중단. 빈 시트를 "로드됨" 으로 보지 않음 |
| `send_message` 에 429·5xx·네트워크 재시도 없음(알림이 몰리는 날 = 레이트리밋 나는 날) | 최대 3회, `retry_after` 존중 |
| 전송 예외를 그대로 로그에 찍음 — requests 예외 문자열에는 봇 토큰이 든 URL 이 있다 | 예외 종류와 HTTP 상태만 기록 |

문제가 있었던 실행은 상태를 저장한 뒤 소유자에게 요약 1건을 보내고 **종료코드 1** 로 끝난다.
테스트 122 → 146. 남은 것: 등록 Stop **이탈** 자체는 알림 조건이 아님(정책 결정 필요), 데드맨(디스패처가 죽으면 아무도 모름),
High/Low NaN 행이 이후 ATR 을 전부 NaN 으로 만드는 문제, 주간 리포트의 조기 return.

## 파일 구조

```
Portfolio_ATR_Monitor/
├── monitor.py          # 메인 진입점 — 스케줄러 / GHA 실행 모드
├── config.py           # 설정 / 포트폴리오 로드 / ATR 파라미터
├── data_collector.py   # yfinance OHLCV 데이터 수집
├── atr_calculator.py   # ATR 계산 / Chandelier Stop / 트리거 감지
├── stop_manager.py     # Stop 레벨 영속성 (data/stop_levels.json)
├── telegram_bot.py     # 텔레그램 전송 + 메시지 포매터
├── visualizer.py       # matplotlib 차트 생성 (PNG bytes)
├── requirements.txt
├── .env.example
└── .github/workflows/atr_monitor.yml
```

---

## 시스템 흐름

```
GitHub Actions (cron)
    │
    ▼
monitor.py
    │
    ├─ fetch_portfolio()     ← yfinance (OHLCV)
    ├─ calc_chandelier_stop()  ← ATR × multiple → Stop 계산
    ├─ update_stop()         ← stop_levels.json 갱신 (상향만)
    ├─ check_immediate_triggers() ← 즉각 대응 신호 감지
    └─ telegram_bot.send_*() ← 알림 전송
```

---

## 스케줄 (KST 기준)

| 시각 | 요일 | 작업 | 내용 |
|---|---|---|---|
| 00:00 ~ 23:30 (30분 간격) | **평일** | **stop_check** | 전 종목 Chandelier Stop 갱신 + 트리거 감지 |
| 00:00 ~ 23:30 (30분 간격) | **주말** | **crypto_stop_check** | 크립토 전용 (KR/US 미장) |
| **17:00** | 평일 | **kr_daily_report** | 국내 종목 ATR 일일 리포트 |
| **09:00** | 매일 | **us_daily_report** | 미국+크립토 ATR 일일 리포트 |
| 수동 | - | 위 작업 전체 | Actions 탭 → Run workflow |

> **stop_check / crypto_stop_check** 는 이벤트 없으면 무음. daily_report 는 무조건 전송.

### 시장별 모니터링 시간대 (KST)

| 시장 | 운영 시간 | 모니터링 |
|---|---|---|
| 국내 (KR) | 09:00~15:30 (공식) → **08:00~17:00** 확장 | 평일 stop_check |
| 미국 Pre-market | **18:00~22:30** (EST 04:00~09:30) | 평일 stop_check |
| 미국 Regular | **22:30~05:00** (EST 09:30~16:00) | 평일 stop_check |
| 미국 After-hours | **05:00~10:00** (EST 16:00~20:00) | 평일 stop_check |
| 크립토 | **24시간 365일** | 평일 stop_check + 주말 crypto_stop_check |

---

## 텔레그램 알림 종류

### stop_check 실행 시 (조건부 발송)

| 알림 | 발송 조건 |
|---|---|
| 🔺 ATR Trailing Stop 갱신 | 등록 포지션의 Stop이 상향됐을 때 |
| 🚨 즉각 대응 트리거 감지 | 급등/급락/갭/Stop근접 신호 감지 시 |

### kr_daily_report 실행 시 (무조건 발송, 평일 KST 17:00)

1. 📈 국내 포트폴리오 ATR 일일 리포트 (국내 종목 요약)
2. ATR% 바차트 이미지 (국내 종목)
3. 📊 ATR Trailing Stop 현황 (국내 종목, Stop거리 오름차순)
4. 종목별 미니 차트 × N장 (Stop근접+스파이크)

### us_daily_report 실행 시 (무조건 발송, 매일 KST 09:00)

1. 🌎 미국/크립토 포트폴리오 ATR 일일 리포트 (미국+크립토 요약)
2. ATR% 바차트 이미지 (미국+크립토)
3. 📊 ATR Trailing Stop 현황 (미국+크립토, Stop거리 오름차순)
4. 종목별 미니 차트 × N장 (Stop근접+스파이크)

### 메시지 포맷 예시

```
⚠️ ATR 스파이크 알림
━━━━━━━━━━━━━━━━
*삼성전자 | 005930.KS*
대상: ISA계좌, 연금저축
ATR 3,200원 | 평균 2,100원 | 배율 1.52x | ATR% 4.41%
━━━━━━━━━━━━━━━━
📅 2026-03-02 09:30
```

```
🔺 ATR Trailing Stop 갱신
━━━━━━━━━━━━━━━━
*AAPL*
대상: 해외증권
현재가 $195.43
━━━━━━━━━━━━━━━━
$178.20  →  $182.50  (+2.41% ↑)
━━━━━━━━━━━━━━━━
⚠️ 증권사 앱 지정가 갱신 필요!
📅 2026-03-02 10:00
```

```
📊 ATR Trailing Stop 현황
━━━━━━━━━━━━━━━━
📅 2026-03-02 15:35
모니터링 15종목 | Stop근접 2개
━━━━━━━━━━━━━━━━

🔴 *NVDA* [해외증권] (US·x2.0)
   현재가 $875.40 | Stop $820.00 | Gap 6.3% | ATR% 3.21%

🟢 *삼성전자 | 005930.KS* [ISA계좌] (KR·x2.0)
   현재가 72,500원 | Stop 67,000원 | Gap 7.6% | ATR% 3.41%
```

---

## 핵심 설계 — ATR Chandelier Stop

### 시장별 ATR 배수 (기본값)

| 시장 | 배수 | 근거 |
|---|---|---|
| KR (한국) | 2.0× | ATR% 중앙값 3.41%, 1.5×는 FSR 39.5%로 과도 |
| US (미국) | 2.0× | ATR% 중앙값 2.32% |
| Crypto | 2.5× | ATR% 중앙값 4.94%, 높은 변동성 반영 |
| ETF | 2.0× | US 주식 수준 |

### ATR% 구간별 배수 보정

| ATR% 구간 | 배수 조정 | 예시 (US 기준) |
|---|---|---|
| ≥ 10% | -0.5 | 2.0 → 1.5× |
| ≥ 7% | -0.25 | 2.0 → 1.75× |
| < 7% | 0 | 2.0× 유지 |

### Stop 갱신 원칙

- **상향만 허용** (하향 절대 불가 — Trailing 원칙)
- `new_stop > current_stop` 일 때만 갱신 + 텔레그램 알림
- `data/stop_levels.json` 에 영속 저장, GHA가 자동 commit/push

---

## 포트폴리오 로드 우선순위

```
1순위: Google Drive (Service Account + 파일 ID)
    → Portfolio.xlsx (MIME 자동 감지: Sheets/xlsx/csv 모두 지원)

2순위: GitHub Secret STOCK_LIST (JSON 문자열, 레거시)
    → {"국내주식": ["005930.KS"], "해외주식": ["AAPL"]}

3순위: 로컬 fallback (코드 내 _PORTFOLIO_FALLBACK)
    → 삼성전자, AAPL, NVDA, BTC-USD, SPY
```

### Portfolio.xlsx 헤더 형식

| 계좌 | 구분 | 종목 | Ticker | 거래일 | 진입가격 |
|---|---|---|---|---|---|
| ISA계좌 | 한국 | 삼성전자 | 005930 | 2024-01-15 | 72000 |
| 해외증권 | 미국 | Apple | AAPL | 2024-02-01 | 185.00 |
| 해외증권 | 크립토 | Bitcoin | BTC | 2024-03-01 | 65000 |

- **Ticker 컬럼** (우선) = yfinance 종목코드 (suffix 없이: `005930`, `AAPL`, `BTC`)
- **종목 컬럼** = 표시용 한글/영문 종목명 (알림 메시지에 `종목명 | 코드` 형식으로 표시)
- **구분 컬럼** → yfinance suffix 자동 적용:
  - 한국 → `.KS` / 코스닥 → `.KQ` / 크립토 → `-USD` / 미국·ETF → 없음
- Ticker 컬럼 없으면 종목 컬럼을 코드로 사용 (레거시 호환)
- 같은 종목이 여러 계좌에 있으면 ATR은 한 번만 계산, 알림에 모든 계좌 표시

---

## GitHub Actions 설정

### 필요한 Secrets (레포 Settings → Secrets)

| Secret 이름 | 필수 | 설명 |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | ✅ | BotFather에서 발급 |
| `TELEGRAM_CHAT_ID` | ✅ | 봇과 대화 후 `/getUpdates`로 확인 |
| `GOOGLE_SERVICE_ACCOUNT_JSON` | 권장 | GCP Service Account JSON 키 전체 |
| `GDRIVE_PORTFOLIO_FILE_ID` | 권장 | Drive URL의 `/d/{ID}/` 부분 |
| `STOCK_LIST` | fallback | `{"국내주식":["005930.KS",...]}` |
| `ACCOUNT_SIZE` | 선택 | 계좌 크기 (원, 기본 10,000,000) |
| `RISK_PER_TRADE` | 선택 | 거래당 리스크 비율 (기본 0.01 = 1%) |

### GCP / Drive 설정 (Mr.Stock-Market-Crawler와 공유)

- **GCP 프로젝트**: (공개 저장소라 기재하지 않음 — GitHub Secrets 참조)
- **Service Account**: (`GOOGLE_SERVICE_ACCOUNT_JSON` Secret 의 client_email)
- **Drive 루트 폴더**: (`GDRIVE_FOLDER_ID` Secret)
- Portfolio.xlsx 위치: Drive `input/` 폴더

---

## 포지션 Stop 수동 등록 (선택 기능)

Chandelier 리포트는 포지션 등록 없이도 전 종목 표시됨.
등록 시 → Stop 갱신 알림 + Breakeven 전환 기능 활성화.

```bash
# 포지션 등록
python monitor.py --add-pos 005930.KS 72000 67000
#                             종목코드  진입가  초기Stop

# 포지션 제거
python monitor.py --remove-pos 005930.KS

# 등록 현황 조회
python monitor.py --list-pos
```

---

## 주요 변경 이력

| 날짜 | 커밋 | 내용 |
|---|---|---|
| 2026-03-02 | `8eab456` | Drive 연동 강화 (xlsx MIME 버그 수정) + position_sizer 분리 |
| 2026-03-02 | `d242da6` | 포트폴리오 중복 심볼 제거 + 리포트 정보 보강 (ATR절대값, ATR%) |
| 2026-03-02 | `1b0c54b` | 포트폴리오 계좌 정보 수집 및 알람 메시지 표시 (대상: XX계좌) |
| 2026-03-02 | `8cb1b42` | 텔레그램 대용량 메시지 분할 전송 / 차트 필터링 (Stop근접+ATR스파이크만) / sleep(2) 추가 |
| 2026-03-03 | `35dbf5c` | 텔레그램 400/429 오류 근본 수정: MAX 4000→2500(이모지 UTF-16), 3회 재시도 + 최소 30초 대기, sleep(4) |
| 2026-03-03 | `1178e1c` | GHA daily_report 스케줄 감지 수정: 정확한 분(minute) 비교 → 시간(hour) 범위 비교 |
| 2026-03-04 | `2ebde26` | 스케줄 전면 재편: 시장별 24h 모니터링 + kr/us daily_report 분리 |
| 2026-03-05 | *(이번)* | 진입가격 ATR 분석 추가: Drive 포트폴리오에서 진입가 수집, 리포트에 수익률·R배수·관리 힌트 표시 |

### 진입가격 기반 ATR 분석 (2026-03-05 추가)

Portfolio.xlsx의 `진입가격` 컬럼을 활용해 **현재가 기준** ATR 분석에 **진입가 기준** 분석을 병행 표시.

#### R배수 (ATR 단위 수익/손실)

```
R배수 = (현재가 - 진입가) / ATR
```

- `+2.3ATR` → 현재 수익이 현재 ATR의 2.3배 → **적극적 Stop 관리** (≥ 2ATR)
- `+1.1ATR` → 수익이 1ATR 이상 → **Breakeven Stop 고려** (≥ 1ATR)
- `-1.6ATR` → 손실 포지션 → **⚠️ 손실 포지션**

#### 일일 리포트 / Chandelier Stop 현황 표시 예시

```
🟢 *AAPL* [해외증권] (US·x2.0)
   현재가 $195.43 | Stop $180.00 | Gap 7.9% | ATR% 2.32%
   진입 $185.00 | +5.6% (+2.3ATR) → Breakeven Stop 고려
```

#### 구현 세부

- `config.py`: `_parse_portfolio_df()`에서 `진입가격` 컬럼 수집 → `SYMBOL_ENTRY_PRICES` 전역 export
  - 동일 종목이 복수 계좌에 있으면 진입가 평균 사용
- `telegram_bot.py`: `_entry_info_line(symbol, close, atr)` 헬퍼 → `fmt_daily_report` / `fmt_chandelier_report` 양쪽에 적용
  - 진입가 미등록 종목은 기존 포맷 그대로 (비침습적)

---

### 텔레그램 전송 오류 원인 및 해결

#### 400 Bad Request (메시지 파싱 실패)
- **원인**: Telegram은 메시지 길이를 UTF-16 code unit 기준 계산. 이모지(🟢, 📈 등)는 SMP 문자로 surrogate pair = 2 code units. 110종목 × 1이모지 ≈ 110 초과 → MAX=4000 Python chars가 4096 Telegram limit 초과
- **해결**: `send_long_message` MAX 4000 → **2500** (이모지 오버헤드 여유 확보)

#### 429 Too Many Requests (Rate Limit)
- **원인 1**: `time.sleep(2)` → 분당 30장, Telegram 봇 한도(분당 ~20장) 초과
- **원인 2**: 이전 retry의 `retry_after` 파싱값이 1~2초로 극소 → 재시도 직후 또 429
- **해결**: `time.sleep(4)` (분당 15장), retry 시 `max(retry_after, 30)` 최소 30초 보장, 3회 루프

#### GHA daily_report 미실행
- **원인**: GHA cron은 지정 시간 대비 10~30분 지연 실행 빈번. 정확한 분(minute) 비교 실패 시 stop_check로 오분류
- **해결**: `MINUTE=35` 정확 비교 → `HOUR=06 AND MINUTE≥30` 범위 비교, `HOUR=13` (stop_check cron 없는 시간대)은 전체 허용

---

## 로컬 실행 (개발/테스트)

```bash
# 의존성 설치
pip install -r requirements.txt

# .env 파일 작성
cp .env.example .env
# → TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID 입력

# 1회 전체 리포트
python monitor.py --once

# Stop 갱신 체크만
python monitor.py --stop-check

# 특정 종목 차트 전송
python monitor.py --chart AAPL

# 스케줄러 데몬 (로컬)
python monitor.py
```

## 2026-08-30 — 상태 파일(stop_levels.json)을 git 커밋 대신 Google Drive 에 보관

- **문제**: public 저장소인데 봇이 매 실행 후 `data/stop_levels.json`(alert_log = 종목별 마지막 알림 이력)을 커밋해 **실제 보유 종목 144개와 편입·제외 시점이 공개 히스토리에 남았다**(봇 커밋 1,200여 건). private 전환은 GitHub Actions 무료 한도(private 합산 2,000분/월)를 넘겨(ATR 단독 ≈1,300분/월) 다른 저장소의 Actions까지 멈추므로 선택하지 않음
- **해결**: `drive_state.py` — 실행 시작 시 Drive 파일을 `data/stop_levels.json`으로 내려받고(pull), 끝날 때 바뀐 경우에만 같은 파일을 `update()`(push, md5 검증). 입력(Portfolio)과 같은 서비스계정·같은 방식. 워크플로우의 커밋 단계와 `contents: write` 권한 삭제, `concurrency` 추가
- **fail-closed**: Drive 파일이 비었거나 JSON 이 아니면, 또는 Actions 에서 `GDRIVE_STATE_FILE_ID` 가 없으면 실행을 중단하고 Telegram 으로 알린다 — 빈 기억으로 돌면 전 종목에 알림을 다시 보내는 스팸이 되기 때문
- **설정**: 서비스계정과 공유된 Drive 폴더에 `stop_levels.json` 을 한 번 만들고(SA 는 새 파일 생성 불가 — 저장 쿼터 0) 파일 ID 를 Secret `GDRIVE_STATE_FILE_ID` 로 등록, 최초 1회 현재 내용을 시드
- 공개 히스토리의 과거 `data/stop_levels.json` 은 `git filter-repo` 로 제거(force push). 테스트 `python -m pytest tests/`

## 2026-09-17 — 예약 실행을 Personal Assistant 디스패처로 이관

- **문제**: GitHub `schedule:` 크론 배달률이 18%(09-12) → 7%(09-15) 로 무너졌다. 하루 84틱을 걸어도 ~6회만 오고 시각이 무작위라, 창(25~30분) 안에 틱이 하나도 안 떨어지는 날이 잦았다. 09-15 에 7.65시간 공백으로 `kr_close` 종가 요약 1건이 실제로 유실됐다(손절 체크는 "배달된 런마다 전 종목" 안전망으로 무사).
- **해결**: Personal Assistant 의 tick 디스패처(Cloud Scheduler 5분 → `workflow_dispatch`)가 **창마다 창 시작 직후 1회** `job=auto` 로 깨운다. 슬롯은 `dispatcher_schedules.py` 가 `market_hours.ALL_WINDOWS` 에서 생성한다 — 창 시작을 5분 격자로 올리고, 겨울·여름 프로브 주로 UTC 변환. US 창은 EDT/EST 두 변형(어느 날이든 하나만 창 안, 다른 하나는 안전망 stop_check 만 하고 끝), `kr_open`+`crypto_2` 는 같은 00:10Z 라 한 항목. 결과 18개 항목 = `dispatcher_schedules.json` → PA `apps/orchestrator/config/gha-schedules.json` 에 복사.
- **워크플로**: `schedule:` 제거(`# (was) cron:` 주석으로 보존), `workflow_dispatch` 와 `GHA_JOB=auto` 폴백 유지. `tests/test_workflow_cron.py`(84틱 불변식) → `tests/test_workflow_trigger.py`·`tests/test_dispatcher_schedules.py`.
- **창을 고칠 때**: `market_hours.ALL_WINDOWS` 수정 → `python dispatcher_schedules.py` → `python -m pytest tests` → `dispatcher_schedules.json` 을 PA 설정에 반영하고 PA 를 배포(슬롯 ±10분 피해서). 실행기(`run_due_windows`)는 바꿀 것 없다.
- **되돌리기**: PA 쪽 `atr-*` 항목 `enabled:false` + 여기 `schedule:` 블록 복원(`# (was) cron:` 값).

