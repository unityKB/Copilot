import json
import math
import os
import re
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit


APP_DIR = os.path.dirname(os.path.abspath(__file__))
HOST = "127.0.0.1"
PORT = 8000
SYMBOL_PATTERN = re.compile(r"^[A-Z][A-Z0-9.-]{0,14}$")
US_EXCHANGES = {"ASE", "BATS", "BTS", "NCM", "NGM", "NMS", "NYS", "NYQ", "OBB", "OQG", "OQX", "PCX", "PNK"}
US_EXCHANGE_NAMES = {"NASDAQ", "NASDAQGS", "NASDAQGM", "NASDAQCM", "NYSE", "NYSE AMERICAN", "NYSE ARCA"}
SECTOR_MAP = {
    "technology": "정보기술",
    "healthcare": "헬스케어",
    "financial services": "금융",
    "consumer cyclical": "임의소비재",
    "consumer defensive": "필수소비재",
    "communication services": "커뮤니케이션 서비스",
    "industrials": "산업재",
    "energy": "에너지",
    "basic materials": "소재",
    "real estate": "부동산",
    "utilities": "유틸리티",
}


def normalize_quote(records):
    if not isinstance(records, list):
        raise ValueError("Yahoo Finance 응답 형식이 올바르지 않습니다.")

    dated_records = [
        record
        for record in records
        if isinstance(record, dict) and isinstance(record.get("date"), str)
    ]
    if not dated_records:
        raise LookupError("종목을 찾을 수 없거나 종가 데이터가 없습니다.")

    latest = max(dated_records, key=lambda record: record["date"])
    price = latest.get("close")
    if isinstance(price, bool) or not isinstance(price, (int, float)) or not math.isfinite(price) or price <= 0:
        raise ValueError("Yahoo Finance 응답에 유효한 종가가 없습니다.")

    return {
        "price": float(price),
        "asOf": latest["date"].split("T", 1)[0],
        "currency": "USD",
    }


def normalize_sector(sector):
    if not isinstance(sector, str):
        return "미분류"
    return SECTOR_MAP.get(sector.strip().lower(), "미분류")


def normalize_company_search(quotes):
    if not isinstance(quotes, list):
        raise ValueError("Yahoo Finance 검색 응답 형식이 올바르지 않습니다.")

    results = []
    seen_symbols = set()
    for item in quotes:
        if not isinstance(item, dict):
            continue
        symbol = item.get("symbol")
        if not isinstance(symbol, str):
            continue
        symbol = symbol.upper()
        if not SYMBOL_PATTERN.fullmatch(symbol) or symbol in seen_symbols:
            continue

        quote_type = str(item.get("quoteType") or "").upper()
        type_display = str(item.get("typeDisp") or "").lower()
        if quote_type and quote_type != "EQUITY":
            continue
        if not quote_type and type_display and type_display not in ("equity", "stock"):
            continue

        exchange_code = str(item.get("exchange") or "").upper()
        exchange_name = str(item.get("exchDisp") or "").upper()
        currency = str(item.get("currency") or "").upper()
        is_us_listing = (
            exchange_code in US_EXCHANGES
            or exchange_name in US_EXCHANGE_NAMES
            or currency == "USD"
        )
        if (currency and currency != "USD") or not is_us_listing:
            continue

        name = item.get("longname") or item.get("shortname") or symbol
        if not isinstance(name, str):
            name = symbol
        results.append({
            "symbol": symbol,
            "name": name,
            "exchange": item.get("exchDisp") or item.get("exchange") or "US",
            "sector": normalize_sector(item.get("sector")),
        })
        seen_symbols.add(symbol)
        if len(results) == 8:
            break
    return results


class QuoteProviderError(Exception):
    pass


class QuoteRateLimitError(Exception):
    pass


def fetch_yfinance_quote(symbol):
    import yfinance as yf
    from yfinance.exceptions import YFException, YFPricesMissingError, YFRateLimitError

    yf.config.debug.hide_exceptions = False
    try:
        history = yf.Ticker(symbol).history(
            period="5d",
            interval="1d",
            auto_adjust=False,
        )
    except YFRateLimitError as error:
        raise QuoteRateLimitError("Yahoo Finance 요청 한도에 도달했습니다. 잠시 후 다시 시도해 주세요.") from error
    except YFPricesMissingError as error:
        raise LookupError("티커를 찾을 수 없거나 종가 데이터가 없습니다.") from error
    except OSError as error:
        raise QuoteProviderError("Yahoo Finance에 연결할 수 없습니다. 네트워크를 확인해 주세요.") from error
    except YFException as error:
        raise QuoteProviderError("Yahoo Finance에서 시세를 조회하지 못했습니다.") from error

    if history.empty or "Close" not in history:
        raise LookupError("티커를 찾을 수 없거나 종가 데이터가 없습니다.")

    closes = history["Close"].dropna()
    if closes.empty:
        raise LookupError("종가 데이터가 없습니다.")

    latest_date = closes.index[-1]
    return normalize_quote([{
        "date": latest_date.date().isoformat(),
        "close": float(closes.iloc[-1]),
    }])


def fetch_yfinance_search(query):
    import yfinance as yf
    from yfinance.exceptions import YFException, YFRateLimitError

    yf.config.debug.hide_exceptions = False
    try:
        search = yf.Search(
            query,
            max_results=8,
            news_count=0,
            lists_count=0,
            raise_errors=True,
        )
    except YFRateLimitError as error:
        raise QuoteRateLimitError("Yahoo Finance 검색 요청 한도에 도달했습니다. 잠시 후 다시 시도해 주세요.") from error
    except OSError as error:
        raise QuoteProviderError("Yahoo Finance에 연결할 수 없습니다. 네트워크를 확인해 주세요.") from error
    except YFException as error:
        raise QuoteProviderError("Yahoo Finance에서 종목을 검색하지 못했습니다.") from error
    return normalize_company_search(search.quotes)


def fetch_yfinance_profile(symbol):
    import yfinance as yf
    from yfinance.exceptions import YFException, YFRateLimitError

    yf.config.debug.hide_exceptions = False
    try:
        info = yf.Ticker(symbol).get_info()
    except YFRateLimitError as error:
        raise QuoteRateLimitError("Yahoo Finance 요청 한도에 도달했습니다. 잠시 후 다시 시도해 주세요.") from error
    except OSError as error:
        raise QuoteProviderError("Yahoo Finance에 연결할 수 없습니다. 네트워크를 확인해 주세요.") from error
    except YFException as error:
        raise QuoteProviderError("Yahoo Finance에서 기업 정보를 조회하지 못했습니다.") from error

    if not isinstance(info, dict):
        raise LookupError("기업 정보를 찾을 수 없습니다.")
    return {
        "name": info.get("longName") or info.get("shortName") or "",
        "sector": normalize_sector(info.get("sector")),
    }


class PortfolioHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=APP_DIR, **kwargs)

    def send_json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urlsplit(self.path)
        if parsed.path == "/api/quote":
            self.handle_quote(parse_qs(parsed.query))
            return
        if parsed.path == "/api/search":
            self.handle_search(parse_qs(parsed.query))
            return
        if parsed.path == "/api/profile":
            self.handle_profile(parse_qs(parsed.query))
            return
        if parsed.path not in ("/", "/stock-portfolio.html"):
            self.send_json(404, {"error": "요청한 경로를 찾을 수 없습니다."})
            return
        self.path = "/stock-portfolio.html"
        super().do_GET()

    def handle_quote(self, query):
        symbols = query.get("symbol", [])
        if len(symbols) != 1 or not SYMBOL_PATTERN.fullmatch(symbols[0]):
            self.send_json(400, {"error": "티커는 영문자로 시작하는 유효한 미국 주식 심볼이어야 합니다."})
            return

        try:
            quote_data = fetch_yfinance_quote(symbols[0])
        except QuoteRateLimitError as error:
            self.send_json(429, {"error": str(error)})
        except QuoteProviderError as error:
            self.send_json(502, {"error": str(error)})
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as error:
            self.send_json(502, {"error": str(error)})
        except LookupError as error:
            self.send_json(404, {"error": str(error)})
        else:
            self.send_json(200, {"symbol": symbols[0], "source": "Yahoo Finance via yfinance", **quote_data})

    def handle_search(self, query):
        terms = query.get("query", [])
        if len(terms) != 1 or not 2 <= len(terms[0].strip()) <= 60:
            self.send_json(400, {"error": "검색어는 2~60자로 입력해 주세요."})
            return

        try:
            results = fetch_yfinance_search(terms[0].strip())
        except QuoteRateLimitError as error:
            self.send_json(429, {"error": str(error)})
        except QuoteProviderError as error:
            self.send_json(502, {"error": str(error)})
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as error:
            self.send_json(502, {"error": str(error)})
        else:
            self.send_json(200, {"results": results})

    def handle_profile(self, query):
        symbols = query.get("symbol", [])
        if len(symbols) != 1 or not SYMBOL_PATTERN.fullmatch(symbols[0]):
            self.send_json(400, {"error": "유효한 미국 주식 티커를 선택해 주세요."})
            return

        try:
            profile = fetch_yfinance_profile(symbols[0])
        except QuoteRateLimitError as error:
            self.send_json(429, {"error": str(error)})
        except QuoteProviderError as error:
            self.send_json(502, {"error": str(error)})
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as error:
            self.send_json(502, {"error": str(error)})
        except LookupError as error:
            self.send_json(404, {"error": str(error)})
        else:
            self.send_json(200, {"symbol": symbols[0], **profile})


def main():
    server = ThreadingHTTPServer((HOST, PORT), PortfolioHandler)
    print(f"포트폴리오 서버: http://{HOST}:{PORT}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n서버를 종료합니다.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()

