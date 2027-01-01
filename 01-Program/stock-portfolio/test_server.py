import unittest
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.error import HTTPError
from urllib.request import urlopen
from unittest.mock import patch

import pandas as pd

from server import (
    PortfolioHandler,
    SYMBOL_PATTERN,
    fetch_yfinance_profile,
    fetch_yfinance_quote,
    fetch_yfinance_search,
    normalize_company_search,
    normalize_quote,
    normalize_sector,
)


class QuoteNormalizationTests(unittest.TestCase):
    def test_uses_latest_validly_dated_close(self):
        result = normalize_quote([
            {"date": "2026-12-30T00:00:00+00:00", "close": 100},
            {"date": "2026-12-31T00:00:00+00:00", "close": 101.25},
        ])

        self.assertEqual(result, {
            "price": 101.25,
            "asOf": "2026-12-31",
            "currency": "USD",
        })

    def test_rejects_response_without_valid_close(self):
        with self.assertRaises(ValueError):
            normalize_quote([{"date": "2026-12-31T00:00:00+00:00", "close": float("nan")}])

    def test_accepts_only_simple_us_ticker_symbols(self):
        self.assertTrue(SYMBOL_PATTERN.fullmatch("BRK.B"))
        self.assertFalse(SYMBOL_PATTERN.fullmatch("../AAPL"))

    def test_search_results_include_only_us_equities(self):
        results = normalize_company_search([
            {
                "symbol": "NVDA",
                "quoteType": "EQUITY",
                "longname": "NVIDIA Corporation",
                "exchange": "NMS",
                "exchDisp": "NASDAQ",
                "currency": "USD",
                "sector": "Technology",
            },
            {"symbol": "^NDX", "quoteType": "INDEX", "currency": "USD", "exchange": "NMS"},
            {"symbol": "SHOP.TO", "quoteType": "EQUITY", "currency": "CAD", "exchange": "TOR"},
        ])

        self.assertEqual(results, [{
            "symbol": "NVDA",
            "name": "NVIDIA Corporation",
            "exchange": "NASDAQ",
            "sector": "정보기술",
        }])

    def test_maps_provider_sectors_to_portfolio_sectors(self):
        self.assertEqual(normalize_sector("Financial Services"), "금융")
        self.assertEqual(normalize_sector("unknown"), "미분류")

    @patch("yfinance.Search")
    def test_searches_yahoo_for_equity_candidates(self, search):
        search.return_value.quotes = [{
            "symbol": "NVDA",
            "quoteType": "EQUITY",
            "shortname": "NVIDIA Corporation",
            "exchange": "NMS",
            "currency": "USD",
        }]

        results = fetch_yfinance_search("NVIDIA")

        self.assertEqual(results[0]["symbol"], "NVDA")
        search.assert_called_once_with(
            "NVIDIA",
            max_results=8,
            news_count=0,
            lists_count=0,
            raise_errors=True,
        )

    @patch("yfinance.Ticker")
    def test_fetches_company_name_and_sector(self, ticker):
        ticker.return_value.get_info.return_value = {
            "longName": "NVIDIA Corporation",
            "sector": "Technology",
        }

        result = fetch_yfinance_profile("NVDA")

        self.assertEqual(result, {"name": "NVIDIA Corporation", "sector": "정보기술"})

    @patch("yfinance.Ticker")
    def test_fetches_latest_daily_price(self, ticker):
        ticker.return_value.history.return_value = pd.DataFrame(
            {"Close": [100.0, 101.25]},
            index=pd.to_datetime(["2026-12-30", "2026-12-31"]),
        )

        result = fetch_yfinance_quote("AAPL")

        self.assertEqual(result["price"], 101.25)
        self.assertEqual(result["asOf"], "2026-12-31")
        ticker.return_value.history.assert_called_once_with(
            period="5d",
            interval="1d",
            auto_adjust=False,
        )


class QuoteRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.http_server = ThreadingHTTPServer(("127.0.0.1", 0), PortfolioHandler)
        cls.server_thread = Thread(target=cls.http_server.serve_forever, daemon=True)
        cls.server_thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.http_server.server_port}"
        cls.url = f"{cls.base_url}/api/quote"

    @classmethod
    def tearDownClass(cls):
        cls.http_server.shutdown()
        cls.http_server.server_close()
        cls.server_thread.join()

    @patch("server.fetch_yfinance_quote", return_value={
        "price": 101.25,
        "asOf": "2026-12-31",
        "currency": "USD",
    })
    def test_quote_route_returns_provider_data(self, fetch_quote):
        with urlopen(f"{self.url}?symbol=AAPL") as response:
            payload = response.read().decode("utf-8")

        self.assertEqual(response.status, 200)
        self.assertIn('"source": "Yahoo Finance via yfinance"', payload)
        fetch_quote.assert_called_once_with("AAPL")

    @patch("server.fetch_yfinance_search", return_value=[{
        "symbol": "NVDA",
        "name": "NVIDIA Corporation",
        "exchange": "NASDAQ",
        "sector": "정보기술",
    }])
    def test_search_route_returns_company_candidates(self, search):
        with urlopen(f"{self.base_url}/api/search?query=NVDA") as response:
            payload = response.read().decode("utf-8")

        self.assertEqual(response.status, 200)
        self.assertIn('"symbol": "NVDA"', payload)
        search.assert_called_once_with("NVDA")

    @patch("server.fetch_yfinance_profile", return_value={
        "name": "NVIDIA Corporation",
        "sector": "정보기술",
    })
    def test_profile_route_returns_sector(self, profile):
        with urlopen(f"{self.base_url}/api/profile?symbol=NVDA") as response:
            payload = response.read().decode("utf-8")

        self.assertEqual(response.status, 200)
        self.assertIn('"sector": "정보기술"', payload)
        profile.assert_called_once_with("NVDA")

    def test_quote_route_rejects_invalid_symbol(self):
        with self.assertRaises(HTTPError) as error:
            urlopen(f"{self.url}?symbol=..%2FAAPL")

        self.assertEqual(error.exception.code, 400)
        error.exception.close()

    def test_root_route_serves_portfolio_page(self):
        with urlopen(self.base_url) as response:
            html = response.read().decode("utf-8")

        self.assertEqual(response.status, 200)
        self.assertIn("내 투자자산, 한눈에 보기", html)


if __name__ == "__main__":
    unittest.main()

