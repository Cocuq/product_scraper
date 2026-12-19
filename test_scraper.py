"""
Unit tests for the product scraper project.

Runs with the standard library only (no pytest required):

    python test_scraper.py
    # or
    python -m unittest test_scraper -v

Covers the data model, price parsing (the trickiest logic), the orchestrator's
market-selection / fallback behaviour, and CSV export.
"""

import json
import os
import re
import tempfile
import unittest
from unittest import mock

from src.models import ProductListing
from src.olxbg_scraper import OLXBGScraper
from src.bazar_scraper import BazarScraper
from src.carsbg_scraper import CarsBGScraper
from src.mobilebg_scraper import MobileBGScraper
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
        self.assertAlmostEqual(CarsBGScraper._parse_price(raw), expected, places=2)
        self.assertAlmostEqual(MobileBGScraper._parse_price(raw), expected, places=2)

    def test_plain_integer(self):
        self.check("50", 50.0)
        self.check("28", 28.0)

    def test_dot_decimal(self):
        self.check("74.14", 74.14)
        self.check("192.93", 192.93)

    def test_comma_decimal(self):
        self.check("149,99", 149.99)
        self.check("8,50", 8.50)

    def test_comma_thousands(self):
        """cars.bg renders prices like '2,399EUR' (US-style comma thousands)."""
        self.check("2,399", 2399.0)
        self.check("2,399EUR", 2399.0)
        self.check("12,500 лв.", 12500.0)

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
        self.assertEqual(CarsBGScraper._parse_price(None), 0.0)
        self.assertEqual(MobileBGScraper._parse_price(None), 0.0)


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


class TestPagination(unittest.TestCase):
    """Both scrapers must walk every results page and de-duplicate listings.

    These tests stub ``requests.get`` so they never touch the network.
    """

    class FakeResponse:
        status_code = 200

        def __init__(self, text):
            self.text = text

        def raise_for_status(self):
            pass

    @staticmethod
    def _olx_page(ads, total_pages):
        """Build a minimal OLX results page with the embedded state object."""
        state = {"listing": {"listing": {"totalPages": total_pages}}}
        cards = "".join(
            f'<div data-testid="l-card">'
            f"<h3>{title}</h3>"
            f'<a href="/d/ad/{slug}.html">link</a>'
            f"<p>{price} €</p>"
            f"<p>Sofia</p>"
            f"</div>"
            for title, slug, price in ads
        )
        state_js = "window.__PRERENDERED_STATE__= " + json.dumps(json.dumps(state)) + ";\n"
        return f"<html><script>{state_js}</script>{cards}</html>"

    def test_olx_walks_all_pages_and_dedupes(self):
        pages = {
            1: self._olx_page(
                [("Ad 1", "ad-1", 10), ("Ad 2", "ad-2", 20)], total_pages=2
            ),
            # Ad 2 repeats (e.g. a promoted ad appearing again).
            2: self._olx_page(
                [("Ad 2", "ad-2", 20), ("Ad 3", "ad-3", 30)], total_pages=2
            ),
        }
        called_urls = []

        def fake_get(url, **_kwargs):
            called_urls.append(url)
            page = 2 if "&page=2" in url else 1
            return self.FakeResponse(pages[page])

        with mock.patch("src.olxbg_scraper.requests.get", side_effect=fake_get), \
             mock.patch("src.olxbg_scraper.time.sleep"):
            results = OLXBGScraper("laptop").scrape("laptop")

        self.assertEqual([l.title for l in results], ["Ad 1", "Ad 2", "Ad 3"])
        self.assertTrue(any("&page=2" in url for url in called_urls))
        self.assertEqual(len(called_urls), 2)

    @staticmethod
    def _bazar_page(ads, max_page):
        cards = "".join(
            f'<div class="listItemContainer">'
            f'<a href="/obiava-{slug}/ad-{slug}" title="{title}"></a>'
            f'<span class="price">{price} €</span>'
            f'<span class="location">Sofia</span>'
            f'<span class="date">today</span>'
            f"</div>"
            for title, slug, price in ads
        )
        return f"<html><script>var maxPage = {max_page};</script>{cards}</html>"

    def test_bazar_walks_all_pages_and_dedupes(self):
        pages = {
            1: self._bazar_page(
                [("Ad 1", "1", 10), ("Ad 2", "2", 20)], max_page=2
            ),
            2: self._bazar_page(
                [("Ad 2", "2", 20), ("Ad 3", "3", 30)], max_page=2
            ),
        }
        called_urls = []

        def fake_get(url, **_kwargs):
            called_urls.append(url)
            page = 2 if "&page=2" in url else 1
            return self.FakeResponse(pages[page])

        with mock.patch("src.bazar_scraper.requests.get", side_effect=fake_get), \
             mock.patch("src.bazar_scraper.time.sleep"):
            results = BazarScraper("laptop").scrape("laptop")

        self.assertEqual([l.title for l in results], ["Ad 1", "Ad 2", "Ad 3"])
        self.assertTrue(any("&page=2" in url for url in called_urls))
        self.assertEqual(len(called_urls), 2)

    def test_olx_stops_when_page_adds_nothing_new(self):
        pages = {
            1: self._olx_page([("Ad 1", "ad-1", 10)], total_pages=25),
            2: self._olx_page([("Ad 1", "ad-1", 10)], total_pages=25),
        }
        called_urls = []

        def fake_get(url, **_kwargs):
            called_urls.append(url)
            page = 2 if "&page=2" in url else 1
            return self.FakeResponse(pages[page])

        with mock.patch("src.olxbg_scraper.requests.get", side_effect=fake_get), \
             mock.patch("src.olxbg_scraper.time.sleep"):
            results = OLXBGScraper("laptop").scrape("laptop")

        self.assertEqual([l.title for l in results], ["Ad 1"])
        self.assertEqual(len(called_urls), 2)


class FakeResponse:
    """Minimal requests.Response stand-in used by the stubbed tests."""

    status_code = 200

    def __init__(self, text):
        self.text = text
        self.encoding = "utf-8"

    def raise_for_status(self):
        pass


class TestCarsBGScraper(unittest.TestCase):
    """cars.bg searches by brand/model chip filters (mdc-chip-set--choice)."""

    @staticmethod
    def _brand_chips():
        """The brandId chip filter group as it appears on carslist.php."""
        chips = ""
        for bid, name in [("0", "Всички"), ("8", "Audi"), ("1", "VW"), ("2", "BMW")]:
            chips += (
                f'<label for="brandId_{bid}"><div class="mdc-chip">'
                f'<div class="mdc-chip__ripple"></div>'
                f'<span class="mdc-chip__text">'
                f'<input type="radio" name="brandId" id="brandId_{bid}" value="{bid}"/>'
                f'<label for="brandId_{bid}">{name}</label>'
                f'</span></div></label>'
            )
        return '<div class="mdc-chip-set mdc-chip-set--choice">' + chips + "</div>"

    @staticmethod
    def _brands_page():
        """A carslist.php page with the brandId chip filter group."""
        return f"<html><body>{TestCarsBGScraper._brand_chips()}</body></html>"

    @staticmethod
    def _models_page():
        """A carmodel.php page with the models[] chip filter group."""
        chips = ""
        for mid, name in [("0", "Всички"), ("1699", "A1"), ("1700", "A4")]:
            chips += (
                f'<label for="modelId_{mid}"><div class="mdc-chip">'
                f'<span class="mdc-chip__text">'
                f'<input type="checkbox" name="models[]" id="modelId_{mid}" value="{mid}"/>'
                f'<label for="modelId_{mid}">{name}</label>'
                f'</span></div></label>'
            )
        return (
            '<html><body>'
            '<div class="mdc-chip-set mdc-chip-set--choice">' + chips + "</div>"
            "</body></html>"
        )

    @staticmethod
    def _offers_page(offers):
        """Build a minimal cars.bg results page: the chip filters plus
        offer-item cards (as the real carslist.php page contains both)."""
        cards = ""
        for oid, title, price, desc in offers:
            cards += (
                f'<div class="mdc-card offer-item" data-reference="{oid}">'
                f'<div class="mdc-card__primary-action">'
                f'<a class="d-grid no-decoration" href="https://www.cars.bg/offer/{oid}">'
                f'<div class="card__primary">'
                f'<h6 class="card__title mdc-typography--headline6 price">{price} EUR</h6>'
                f"</div>"
                f'<div class="card__primary">'
                f'<h5 class="card__title mdc-typography--headline5">{title}</h5>'
                f"</div>"
                f'<div class="card__secondary mdc-typography--body1">2010, Дизел</div>'
                f'<div class="card__secondary mdc-typography--body2">{desc}</div>'
                f"</a></div>"
                f'<div class="card__footer">частно лице, София</div>'
                f"</div>"
            )
        return (
            "<html><body>"
            + TestCarsBGScraper._brand_chips()
            + cards
            + "</body></html>"
        )

    def test_fetch_brands_parses_chip_group(self):
        scraper = CarsBGScraper()
        with mock.patch("src.carsbg_scraper.requests.get") as fake_get:
            fake_get.return_value = FakeResponse(self._brands_page())
            brands = scraper.fetch_brands()
        self.assertIn(("8", "Audi"), brands)
        self.assertIn(("1", "VW"), brands)

    def test_fetch_models_parses_chip_group(self):
        scraper = CarsBGScraper()
        with mock.patch("src.carsbg_scraper.requests.get") as fake_get:
            fake_get.return_value = FakeResponse(self._models_page())
            models = scraper.fetch_models("8")
        # The "Всички" (id 0) chip is dropped.
        self.assertIn(("1699", "A1"), models)
        self.assertIn(("1700", "A4"), models)
        self.assertNotIn(("0", "Всички"), models)

    def test_parse_listings(self):
        scraper = CarsBGScraper()
        html = self._offers_page(
            [("abc123", "Audi A1 1.6 TDI", "4 400", "Продавам Audi A1 в добро състояние")]
        )
        listings = scraper._parse_listings(html)
        self.assertEqual(len(listings), 1)
        l = listings[0]
        self.assertEqual(l.title, "Audi A1 1.6 TDI")
        self.assertAlmostEqual(l.price, 4400.0)
        self.assertEqual(l.url, "https://www.cars.bg/offer/abc123")
        self.assertEqual(l.description, "Продавам Audi A1 в добро състояние")
        self.assertEqual(l.source, "Cars.bg")

    def test_build_search_url(self):
        scraper = CarsBGScraper()
        self.assertEqual(
            scraper.build_search_url("8", "1699"),
            "https://www.cars.bg/carslist.php?brandId=8&models%5B%5D=1699",
        )
        self.assertEqual(
            scraper.build_search_url("8", "1699", page=2),
            "https://www.cars.bg/carslist.php?brandId=8&models%5B%5D=1699&page=2",
        )
        self.assertEqual(
            scraper.build_search_url(None, None),
            "https://www.cars.bg/carslist.php",
        )

    def test_brand_alias_resolution(self):
        """The shared selector may use 'Volkswagen'; cars.bg chips say 'VW'."""
        scraper = CarsBGScraper()
        with mock.patch("src.carsbg_scraper.requests.get") as fake_get:
            fake_get.return_value = FakeResponse(self._brands_page())
            self.assertEqual(scraper._resolve_brand_id("Volkswagen"), "1")
            self.assertEqual(scraper._resolve_brand_id("audi"), "8")
            self.assertEqual(scraper._resolve_brand_id("BMW"), "2")
            self.assertIsNone(scraper._resolve_brand_id("Nonexistent Motors"))

    def test_walks_all_pages_and_dedupes(self):
        pages = {
            1: self._offers_page(
                [("a1", "Ad 1", "10", "d1"), ("a2", "Ad 2", "20", "d2")]
            ),
            # Ad 2 repeats (promoted ad appearing again).
            2: self._offers_page(
                [("a2", "Ad 2", "20", "d2"), ("a3", "Ad 3", "30", "d3")]
            ),
        }
        called_urls = []

        def fake_get(url, **_kwargs):
            called_urls.append(url)
            m = re.search(r"page=(\d+)", url)
            page = int(m.group(1)) if m else 1
            if page > 2:
                # No further pages — the scraper must stop on an empty page.
                return FakeResponse("<html><body></body></html>")
            return FakeResponse(pages[page])

        with mock.patch("src.carsbg_scraper.requests.get", side_effect=fake_get), \
             mock.patch("src.carsbg_scraper.time.sleep"):
            results = CarsBGScraper(brand="8").scrape("ignored")

        self.assertEqual([l.title for l in results], ["Ad 1", "Ad 2", "Ad 3"])
        self.assertTrue(any("brandId=8" in url for url in called_urls))
        self.assertEqual(len(called_urls), 3)  # pages 1, 2, then an empty page 3

    def test_stops_when_page_adds_nothing_new(self):
        same = self._offers_page([("a1", "Ad 1", "10", "d1")])

        def fake_get(url, **_kwargs):
            return FakeResponse(same)

        with mock.patch("src.carsbg_scraper.requests.get", side_effect=fake_get), \
             mock.patch("src.carsbg_scraper.time.sleep"):
            results = CarsBGScraper().scrape("ignored")

        self.assertEqual([l.title for l in results], ["Ad 1"])


class TestMobileBGScraper(unittest.TestCase):
    """mobile.bg searches by the searchForms AUTO filter (category + marka + model)."""

    @staticmethod
    def _category_page():
        """A category listing page with brand filter links."""
        links = ""
        for slug, name in [("audi", "Audi (16491)"), ("bmw", "BMW (20973)")]:
            links += (
                f'<a href="//www.mobile.bg/obiavi/avtomobili-dzhipove/{slug}">{name}</a>'
            )
        # Pagination link that must be ignored.
        links += '<a href="//www.mobile.bg/obiavi/avtomobili-dzhipove/p-2">2</a>'
        return f"<html><body>{links}</body></html>"

    @staticmethod
    def _brand_page():
        """A brand page with model filter links."""
        links = ""
        for slug, name in [("a4", "A4 (2771)"), ("a3", "A3 (1601)")]:
            links += (
                f'<a href="//www.mobile.bg/obiavi/avtomobili-dzhipove/audi/{slug}">{name}</a>'
            )
        links += '<a href="//www.mobile.bg/obiavi/avtomobili-dzhipove/audi/p-2">2</a>'
        return f"<html><body>{links}</body></html>"

    @staticmethod
    def _ads_page(ads):
        """Build a minimal mobile.bg results page with item cards."""
        cards = ""
        for aid, title, price, desc in ads:
            cards += (
                f'<div class="item TOP" id="ida{aid}">'
                f'<div class="text">'
                f'<div class="zaglavie">'
                f'<a class="title saveSlink" '
                f'href="//www.mobile.bg/obiava-{aid}-audi">{title}</a>'
                f'<div class="price"><div>{price} €</div></div>'
                f"</div>"
                f'<div class="params"><span>2011 г.</span></div>'
                f'<div class="info">{desc}</div>'
                f'<div class="seller"><div class="location">обл. Габрово</div></div>'
                f"</div></div>"
            )
        return f"<html><body>{cards}</body></html>"

    def test_fetch_brands_parses_filter_links(self):
        scraper = MobileBGScraper()
        with mock.patch("src.mobilebg_scraper.requests.get") as fake_get:
            fake_get.return_value = FakeResponse(self._category_page())
            brands = scraper.fetch_brands()
        self.assertIn(("audi", "Audi"), brands)
        self.assertIn(("bmw", "BMW"), brands)
        # Pagination links are not brands.
        self.assertNotIn(("p-2", "2"), brands)

    def test_fetch_models_parses_filter_links(self):
        scraper = MobileBGScraper()
        with mock.patch("src.mobilebg_scraper.requests.get") as fake_get:
            fake_get.return_value = FakeResponse(self._brand_page())
            models = scraper.fetch_models("Audi")
        self.assertIn(("a4", "A4"), models)
        self.assertIn(("a3", "A3"), models)

    def test_slugify(self):
        self.assertEqual(MobileBGScraper.slugify("Mercedes-Benz"), "mercedes-benz")
        self.assertEqual(MobileBGScraper.slugify("Alfa Romeo"), "alfa-romeo")
        self.assertEqual(MobileBGScraper.slugify("A4 Allroad"), "a4-allroad")
        self.assertEqual(MobileBGScraper.slugify("VW"), "vw")

    def test_parse_listings(self):
        scraper = MobileBGScraper()
        html = self._ads_page(
            [("12345", "Audi A1 1.4 Бензин", "4 500", "Нов внос от Германия")]
        )
        listings = scraper._parse_listings(html)
        self.assertEqual(len(listings), 1)
        l = listings[0]
        self.assertEqual(l.title, "Audi A1 1.4 Бензин")
        self.assertAlmostEqual(l.price, 4500.0)
        self.assertEqual(l.url, "https://www.mobile.bg/obiava-12345-audi")
        self.assertEqual(l.description, "Нов внос от Германия")
        self.assertEqual(l.source, "Mobile.bg")

    def test_build_search_url(self):
        scraper = MobileBGScraper()
        self.assertEqual(
            scraper.build_search_url("audi", "a4"),
            "https://www.mobile.bg/obiavi/avtomobili-dzhipove/audi/a4",
        )
        self.assertEqual(
            scraper.build_search_url("audi", "a4", page=2),
            "https://www.mobile.bg/obiavi/avtomobili-dzhipove/audi/a4/p-2",
        )
        self.assertEqual(
            scraper.build_search_url(),
            "https://www.mobile.bg/obiavi/avtomobili-dzhipove",
        )

    def test_walks_all_pages_and_dedupes(self):
        pages = {
            1: self._ads_page(
                [("1", "Ad 1", "10", "d1"), ("2", "Ad 2", "20", "d2")]
            ),
            2: self._ads_page(
                [("2", "Ad 2", "20", "d2"), ("3", "Ad 3", "30", "d3")]
            ),
        }
        called_urls = []

        def fake_get(url, **_kwargs):
            called_urls.append(url)
            m = re.search(r"/p-(\d+)", url)
            page = int(m.group(1)) if m else 1
            if page > 2:
                # No further pages — the scraper must stop on an empty page.
                return FakeResponse("<html><body></body></html>")
            return FakeResponse(pages[page])

        with mock.patch("src.mobilebg_scraper.requests.get", side_effect=fake_get), \
             mock.patch("src.mobilebg_scraper.time.sleep"):
            results = MobileBGScraper(brand="Audi", model="A4").scrape("ignored")

        self.assertEqual([l.title for l in results], ["Ad 1", "Ad 2", "Ad 3"])
        self.assertTrue(any("/audi/a4" in url for url in called_urls))
        self.assertEqual(len(called_urls), 3)  # pages 1, 2, then an empty page 3

    def test_stops_when_page_adds_nothing_new(self):
        same = self._ads_page([("1", "Ad 1", "10", "d1")])

        def fake_get(url, **_kwargs):
            return FakeResponse(same)

        with mock.patch("src.mobilebg_scraper.requests.get", side_effect=fake_get), \
             mock.patch("src.mobilebg_scraper.time.sleep"):
            results = MobileBGScraper().scrape("ignored")

        self.assertEqual([l.title for l in results], ["Ad 1"])


class TestCarMarketsOrchestration(unittest.TestCase):
    """ProductScraper must wire brand/model through to the car marketplaces."""

    def test_init_stores_brand_and_model(self):
        scraper = ProductScraper(
            "laptop", {"Carsbg", "Mobilebg"}, brand="Audi", model="A4"
        )
        self.assertEqual(scraper.brand, "Audi")
        self.assertEqual(scraper.model, "A4")

    def test_car_markets_run_with_brand_model(self):
        cars_html = TestCarsBGScraper._offers_page(
            [("c1", "Audi A4", "10000", "desc cars")]
        )
        mobile_html = TestMobileBGScraper._ads_page(
            [("m1", "Audi A4", "9500", "desc mobile")]
        )

        # Both scrapers import the same `requests` module, so a single patch
        # with a URL dispatcher stands in for both sites.
        def fake_get(url, **_kwargs):
            if "cars.bg" in url:
                return FakeResponse(cars_html)
            return FakeResponse(mobile_html)

        scraper = ProductScraper(
            "ignored", {"Carsbg", "Mobilebg"}, brand="Audi", model="A4"
        )
        with mock.patch("requests.get", side_effect=fake_get), \
             mock.patch("src.carsbg_scraper.time.sleep"), \
             mock.patch("src.mobilebg_scraper.time.sleep"):
            results = scraper.run()

        sources = {l.source for l in results}
        self.assertEqual(sources, {"Cars.bg", "Mobile.bg"})
        titles = {l.title for l in results}
        self.assertEqual(titles, {"Audi A4"})


class TestVehicleKeywordDerivation(unittest.TestCase):
    """When cars.bg / mobile.bg are selected, OLX and Bazar search with the
    vehicle brand/model from the dropdown instead of the plain keyword."""

    def test_keyword_for_uses_brand_model_when_car_markets_selected(self):
        scraper = ProductScraper(
            "graphics cards",
            {"OLXbg", "Bazarbg", "Carsbg", "Mobilebg"},
            brand="Audi",
            model="A4",
        )
        self.assertEqual(scraper._keyword_for("OLXbg"), "Audi A4")
        self.assertEqual(scraper._keyword_for("Bazarbg"), "Audi A4")
        self.assertEqual(scraper._keyword_for("Facebook"), "Audi A4")

    def test_keyword_for_unchanged_without_car_markets(self):
        scraper = ProductScraper(
            "graphics cards", {"OLXbg", "Bazarbg"}, brand="Audi", model="A4"
        )
        self.assertEqual(scraper._keyword_for("OLXbg"), "graphics cards")
        self.assertEqual(scraper._keyword_for("Bazarbg"), "graphics cards")

    def test_keyword_for_brand_only(self):
        scraper = ProductScraper("k", {"Carsbg"}, brand="BMW")
        self.assertEqual(scraper.vehicle_keyword(), "BMW")
        self.assertEqual(scraper._keyword_for("OLXbg"), "BMW")

    def test_keyword_for_no_vehicle_selection(self):
        scraper = ProductScraper("k", {"Carsbg", "Mobilebg"})
        self.assertEqual(scraper._keyword_for("OLXbg"), "k")

    def test_run_uses_vehicle_keyword_for_olx_and_bazar(self):
        """End-to-end: the URLs OLX/Bazar receive must carry q=Audi+A4."""
        called_urls = []

        def fake_get(url, **_kwargs):
            called_urls.append(url)
            if "cars.bg" in url:
                return FakeResponse(
                    TestCarsBGScraper._offers_page(
                        [("c1", "Audi A4", "10000", "desc cars")]
                    )
                )
            if "mobile.bg" in url:
                return FakeResponse(
                    TestMobileBGScraper._ads_page(
                        [("m1", "Audi A4", "9500", "desc mobile")]
                    )
                )
            if "olx.bg" in url:
                return FakeResponse(
                    TestPagination._olx_page(
                        [("o1", "audi-a4", 10000)], total_pages=1
                    )
                )
            return FakeResponse(
                TestPagination._bazar_page([("b1", "1", 10000)], max_page=1)
            )

        scraper = ProductScraper(
            "graphics cards",
            {"OLXbg", "Bazarbg", "Carsbg", "Mobilebg"},
            brand="Audi",
            model="A4",
        )
        with mock.patch("requests.get", side_effect=fake_get), \
             mock.patch("src.carsbg_scraper.time.sleep"), \
             mock.patch("src.mobilebg_scraper.time.sleep"), \
             mock.patch("src.olxbg_scraper.time.sleep"), \
             mock.patch("src.bazar_scraper.time.sleep"):
            results = scraper.run()

        # All four markets produced listings.
        self.assertEqual(
            {l.source for l in results},
            {"Cars.bg", "Mobile.bg", "OLX.bg", "Bazar.bg"},
        )
        # OLX and Bazar searched with the vehicle brand/model, not 'graphics cards'.
        olx_urls = [u for u in called_urls if "olx.bg" in u]
        bazar_urls = [u for u in called_urls if "bazar.bg" in u]
        self.assertTrue(olx_urls)
        self.assertTrue(bazar_urls)
        for u in olx_urls:
            self.assertIn("q=Audi+A4", u)
        for u in bazar_urls:
            self.assertIn("q=Audi+A4", u)
        # The car marketplaces still used their own brand/model filters.
        self.assertTrue(any("brandId=8" in u for u in called_urls if "cars.bg" in u))
        self.assertTrue(any("/audi/a4" in u for u in called_urls if "mobile.bg" in u))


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