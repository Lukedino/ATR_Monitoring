"""시트에서 온 티커가 URL 경로를 바꾸지 못하게 한다 (2026-W50 보안 점검 낮음 data_collector.py:154).

네이버 조회 URL 의 경로에 티커 앞부분(code6)이 그대로 들어간다. '/', '?', '#', '..' 이 든 값이면
같은 호스트의 다른 경로를 요청하게 된다. 요청 전에 6자리 영숫자 코드만 받고, 포트폴리오
파싱 단계에서도 티커 허용 문자를 영숫자와 . - = ^ 로 제한한다. 네트워크는 쓰지 않는다.
"""
import pytest

import config
import data_collector as collector


@pytest.mark.parametrize("code6", ["../x1", "00593?", "0059#3", "a/b/cd", "..", "", "0059300", "00593", "abc123"])
def test_naver_lookup_rejects_non_code_before_any_request(monkeypatch, code6):
    monkeypatch.setattr(collector.requests, "get", lambda *a, **k: pytest.fail("request must not be sent"))
    assert collector._fetch_naver_kr_price(code6) is None


@pytest.mark.parametrize("code6", ["005930", "0001A0"])
def test_naver_lookup_accepts_six_character_codes(monkeypatch, code6):
    seen = []

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {"closePrice": "1,234"}

    monkeypatch.setattr(collector.requests, "get", lambda url, **k: seen.append(url) or Response())
    assert collector._fetch_naver_kr_price(code6) == 1234.0
    assert seen == [f"https://m.stock.naver.com/api/stock/{code6}/basic"]


@pytest.mark.parametrize("ticker", ["AAPL", "BRK-B", "BRK.B", "005930.KS", "KRW=X", "^GSPC", "BTC-USD"])
def test_portfolio_ticker_charset_accepts_market_symbols(ticker):
    assert config._cell_text(ticker, identifier=True) == ticker


@pytest.mark.parametrize("ticker", ["../AAPL", "AAPL/x", "AAPL?x=1", "AAPL#x", "A&B", "삼성전자", "AAPL'", "A%2F"])
def test_portfolio_ticker_charset_rejects_url_and_shell_characters(ticker):
    with pytest.raises(ValueError, match="portfolio_symbol_invalid"):
        config._cell_text(ticker, identifier=True)


def test_stock_list_symbols_use_the_same_charset():
    assert config._validated_portfolio({"US": ["AAPL", "BRK-B"]}) == {"US": ["AAPL", "BRK-B"]}
    with pytest.raises(ValueError, match="portfolio_symbol_invalid"):
        config._validated_portfolio({"US": ["AAPL/../x"]})
