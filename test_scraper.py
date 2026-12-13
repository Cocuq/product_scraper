"""
Unit tests for the product scraper project.

Runs with the standard library only (no pytest required):

    python test_scraper.py
    # or
    python -m unittest test_scraper -v

Covers the data model, price parsing (the trickiest logic), the orchestrator's
market-selection / fallback behaviour, and CSV export.
"""

import os
import tempfile
import unittest

from src.models import ProductListing
from src.olxbg_scraper import OLXBGScraper
from src.bazar_scraper import BazarScraper
from scraper import ProductScraper, export_listings_to_csv, CSV_FIELDNAMES


class TestProductListing(unittest.TestCase):
    def test_defaults(self):
        listing = ProductListing(title="Widget", url="http://example.com/1")
        self.assertEqual(listing.title, "Widget")
        self.assertEqual(listing.url, "http://example.com/1")
        self.assertEqual(listing.price, 0.0)
        self.assertEqual(listing.description, "")
        self.assertEqual(listing.source, "Unknown")

    def test_full(self):
        listing = ProductListing(
            title="A", url="u", price=9.99, description="desc", source="OLX.bg"
        )
        self.assertEqual(listing.price, 9.99)
        self.assertEqual(listing.source, "OLX.bg")


class TestPriceParsing(unittest.TestCase):
    """The price parser must handle both '.' and ',' decimal conventions."""

    def check(self, raw, expected):
        self.assertAlmostEqual(OLXBGScraper._parse_price(raw), expected, places=2)
        self.assertAlmostEqual(BazarScraper._parse_price(raw), expected, places=2)

    def test_plain_integer(self):
        self.check("50", 50.0)
        self.check("28", 28.0)

    def test_dot_decimal(self):
        self.check("74.14", 74.14)
        self.check("192.93", 192.93)

    def test_comma_decimal(self):
        self.check("149,99", 149.99)
        self.check("8,50", 8.50)

    def test_currency_suffix(self):
        self.check("8€", 8.0)
        self.check("149,99€", 149.99)
        self.check("50 €", 50.0)

    def test_thousands_space(self):
        self.check("1 200", 1200.0)
        self.check("1 200 лв.", 1200.0)

    def test_dot_thousands_comma_decimal(self):
        self.check("1.200,50", 1200.50)

    def test_non_numeric_returns_zero(self):
        self.check("Договаряне", 0.0)   # "negotiable"
        self.check("", 0.0)
        self.check("N/A", 0.0)

    def test_none_returns_zero(self):
        self.assertEqual(OLXBGScraper._parse_price(None), 0.0)
        self.assertEqual(BazarScraper._parse_price(None), 0.0)


class TestOrchestrator(unittest.TestCase):
    def test_init_stores_config(self):
        scraper = ProductScraper("laptop", {"OLXbg", "Bazarbg"})
        self.assertEqual(scraper.keyword, "laptop")
        self.assertEqual(scraper.search_markets, {"OLXbg", "Bazarbg"})
        self.assertTrue(scraper.output_file.endswith("listings_output.csv"))

    def test_run_market_fallback_when_empty(self):
        """A scraper returning [] should still produce one labelled fallback entry."""

        class EmptyScraper:
            def scrape(self, keyword, fetch_descriptions=False):
                return []

        scraper = ProductScraper("test", {"OLXbg"})
        scraper._run_market(EmptyScraper(), "OLXbg")
        self.assertEqual(len(scraper.results), 1)
        self.assertEqual(scraper.results[0].source, "OLXbg")
        self.assertIn("Fallback", scraper.results[0].title)

    def test_run_market_appends_listings(self):
        listing = ProductListing(title="X", url="u", source="OLX.bg")

        class OneScraper:
            def scrape(self, keyword, fetch_descriptions=False):
                return [listing]

        scraper = ProductScraper("test", {"OLXbg"})
        scraper._run_market(OneScraper(), "OLXbg")
        self.assertEqual(scraper.results, [listing])

    def test_run_market_handles_exception(self):
        class BoomScraper:
            def scrape(self, keyword, fetch_descriptions=False):
                raise RuntimeError("network down")

        scraper = ProductScraper("test", {"OLXbg"})
        # Should not raise; should add a fallback entry.
        scraper._run_market(BoomScraper(), "OLXbg")
        self.assertEqual(len(scraper.results), 1)

    def test_description_keywords_parsed_and_cleaned(self):
        scraper = ProductScraper(
            "x", {"OLXbg"}, description_keywords=[" gaming ", "", "rgb", None]
        )
        self.assertEqual(scraper.description_keywords, ["gaming", "rgb"])

    def test_description_filter_no_keywords_matches_all(self):
        scraper = ProductScraper("x", {"OLXbg"})
        listing = ProductListing(title="A", url="u", description="anything at all")
        self.assertTrue(scraper._description_matches(listing))

    def test_description_filter_any_keyword_case_insensitive(self):
        scraper = ProductScraper(
            "x", {"OLXbg"}, description_keywords=["gaming", "RGB"]
        )
        self.assertTrue(
            scraper._description_matches(
                ProductListing(title="A", url="u", description="a GAMING pc")
            )
        )
        self.assertTrue(
            scraper._description_matches(
                ProductListing(title="B", url="u", description="has rgb lighting")
            )
        )
        self.assertFalse(
            scraper._description_matches(
                ProductListing(title="C", url="u", description="plain office build")
            )
        )

    def test_description_filter_empty_description(self):
        scraper = ProductScraper("x", {"OLXbg"}, description_keywords=["gaming"])
        self.assertFalse(
            scraper._description_matches(
                ProductListing(title="A", url="u", description="")
            )
        )


class TestCsvExport(unittest.TestCase):
    def test_export_writes_header_and_rows(self):
        listings = [
            ProductListing(title="A", url="u1", price=1.5, description="d", source="S1"),
            ProductListing(title="B", url="u2", price=2.0, description="", source="S2"),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "out.csv")
            export_listings_to_csv(listings, path)
            self.assertTrue(os.path.exists(path))
            with open(path, encoding="utf-8") as f:
                lines = f.read().strip().splitlines()
            self.assertEqual(lines[0], ",".join(CSV_FIELDNAMES))
            self.assertEqual(len(lines), 3)  # header + 2 rows
            self.assertIn("A", lines[1])
            self.assertIn("S1", lines[1])

    def test_export_empty_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "out.csv")
            export_listings_to_csv([], path)
            with open(path, encoding="utf-8") as f:
                content = f.read().strip()
            self.assertEqual(content, ",".join(CSV_FIELDNAMES))


if __name__ == "__main__":
    unittest.main(verbosity=2)