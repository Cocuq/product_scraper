from src.models import ProductListing
from bs4 import BeautifulSoup
import requests
import re
import json
from urllib.parse import urljoin
from concurrent.futures import ThreadPoolExecutor
from typing import List


class OLXBGScraper:
    """
    Scraper for OLX.bg. Implements the actual HTTP request and HTML parsing logic.

    The live OLX.bg search page renders each listing as an element with
    ``data-testid="l-card"``. Inside each card:
      - the title is in a heading (``h2``/``h3``/``h4``/``h6``)
      - the price is in a ``<p>`` such as ``50 €`` or ``1 200 лв.``
      - the detail link is an ``<a>`` whose href contains ``/d/ad/``
    """

    def __init__(self, keyword: str):
        self.keyword = keyword
        # OLX.bg electronics search endpoint. The keyword is URL-encoded.
        self.base_url = f"https://www.olx.bg/elektronika/?q={keyword.replace(' ', '+')}"
        print(f"OLXBGScraper initialized for keyword: {self.keyword}")

    def scrape(self, keyword: str, fetch_descriptions: bool = False) -> List[ProductListing]:
        """
        Main method to run the scraping process.

        When ``fetch_descriptions`` is True, each listing's detail ("ad") page is
        opened and its full product description is stored on the listing.
        """
        self.keyword = keyword
        print(f"--- OLX.bg Scraper Execution for keyword: {self.keyword} ---")
        listings = self._fetch_olxbg_data(self.keyword)
        if fetch_descriptions:
            self._enrich_descriptions(listings)
        return listings

    def fetch_description(self, url: str) -> str:
        """Open a listing's ad page and return its full product description.

        OLX embeds the description in JSON-LD (``application/ld+json``); we fall
        back to the ``<meta name="description">`` tag if that is absent.
        """
        if not url or url == "N/A":
            return ""
        try:
            headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
            }
            response = requests.get(url, headers=headers, timeout=20)
            response.raise_for_status()
            soup = BeautifulSoup(response.text, "html.parser")

            # 1. JSON-LD description (cleanest source on OLX).
            for script in soup.find_all("script", type="application/ld+json"):
                try:
                    data = json.loads(script.string or script.get_text())
                except (ValueError, TypeError):
                    continue
                items = data if isinstance(data, list) else [data]
                for item in items:
                    if isinstance(item, dict) and item.get("description"):
                        return str(item["description"]).strip()

            # 2. Fallback: meta description.
            meta = soup.find("meta", attrs={"name": "description"})
            if meta and meta.get("content"):
                return meta["content"].strip()
            return ""
        except requests.exceptions.RequestException:
            return ""
        except Exception:  # noqa: BLE001 — a bad detail page should not break the run
            return ""

    def _enrich_descriptions(self, listings: List[ProductListing]) -> None:
        """Fetch each listing's ad page and replace its thin description with the
        full product description. Uses a small thread pool to keep it fast."""
        if not listings:
            return
        print(f"Opening {len(listings)} OLX ad page(s) for full descriptions...")

        def work(listing):
            listing.description = self.fetch_description(listing.url) or listing.description

        with ThreadPoolExecutor(max_workers=5) as pool:
            list(pool.map(work, listings))

    @staticmethod
    def _parse_price(text: str) -> float:
        """Convert a raw price string into a float.

        Handles the common Bulgarian/European formats seen on these marketplaces:
          '50', '74.14', '192.93'   -> '.' used as the decimal separator
          '149,99'                  -> ',' used as the decimal separator
          '1 200', '1.200,50'       -> space/'.' as thousands separator
        Returns 0.0 when no number is present (e.g. 'Договаряне' = negotiable).
        """
        if not text:
            return 0.0
        # Grab the first number-like run (digits with ., , and spaces).
        m = re.search(r"\d[\d.,\s]*", text)
        if not m:
            return 0.0
        num = m.group(0).replace(" ", "")
        # The separator that appears LAST is the decimal point; the other is a
        # thousands separator. This disambiguates '74.14' vs '1.200,50'.
        last_dot = num.rfind(".")
        last_comma = num.rfind(",")
        if last_dot == -1 and last_comma == -1:
            return float(num)
        if last_dot > last_comma:
            # '.' is decimal (e.g. '74.14', '1,200.50'); ',' is thousands.
            return float(num.replace(",", ""))
        # ',' is decimal (e.g. '149,99', '1.200,50'); '.' is thousands.
        return float(num.replace(".", "").replace(",", "."))

    def _extract_price(self, container) -> float:
        """Find the most specific price-like element inside a listing card.

        We walk the card's leaf-level elements and keep the best candidate:
        one that contains a currency symbol (preferred) or is purely numeric,
        with the shortest text winning so we pick the tightest price node
        instead of a large wrapper that happens to contain a currency symbol.
        """
        best = None  # (score, text)
        for el in container.find_all(["p", "span", "strong", "div"]):
            text = el.get_text(strip=True)
            if not text or len(text) > 40:
                continue
            has_currency = bool(re.search(r"(€|лв|lev)", text, re.IGNORECASE))
            is_numeric = bool(re.fullmatch(r"[\d\s.,]+", text))
            if has_currency or is_numeric:
                score = (0 if has_currency else 1, len(text))
                if best is None or score < best[0]:
                    best = (score, text)
        return self._parse_price(best[1]) if best else 0.0

    def _fetch_olxbg_data(self, keyword: str) -> List[ProductListing]:
        """
        Fetches the HTML content and parses it into ProductListing objects.
        """
        try:
            headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
            }
            print(f"Fetching HTML from: {self.base_url}")
            response = requests.get(self.base_url, headers=headers, timeout=20)
            response.raise_for_status()
            html_content = response.text

            soup = BeautifulSoup(html_content, "html.parser")
            products = []

            # --- Primary selector: data-testid="l-card" (current OLX.bg markup) ---
            listing_containers = soup.find_all(attrs={"data-testid": "l-card"})

            # --- Fallback: common class-name patterns in case markup changes ---
            if not listing_containers:
                listing_containers = soup.find_all(
                    ["div", "article"],
                    class_=re.compile(r"ad-card|product-card|listing-item|l-card"),
                )

            if not listing_containers:
                print("No listing containers found using the current selectors. Returning empty list.")
                return []

            print(f"Found {len(listing_containers)} potential listing containers.")

            for container in listing_containers:
                # 1. Title: first heading element inside the card.
                title_tag = container.find(["h2", "h3", "h4", "h6"])
                title = title_tag.get_text(strip=True) if title_tag else "N/A"

                # 2. URL: the main detail link (contains /d/ad/ on OLX.bg).
                url_tag = container.find("a", href=re.compile(r"/d/ad/"))
                if not url_tag:
                    url_tag = container.find("a", href=True)
                url = (
                    urljoin(self.base_url, url_tag["href"])
                    if url_tag and url_tag.has_attr("href")
                    else "N/A"
                )

                # 3. Price: first element that looks like a price.
                price = self._extract_price(container)

                # 4. Description: prefer a dedicated description node, otherwise
                #    fall back to any short paragraph that is not the price line.
                description = "No description available."
                desc_tag = container.find(
                    ["p", "div"], class_=re.compile(r"description|content|details", re.I)
                )
                if desc_tag:
                    description = desc_tag.get_text(strip=True)
                else:
                    for p in container.find_all("p"):
                        text = p.get_text(strip=True)
                        # Skip the price line and location/date line.
                        if text and not re.search(r"(€|лв)", text) and len(text) < 200:
                            description = text
                            break

                # Only append if we found a title (basic sanity check).
                if title != "N/A":
                    products.append(
                        ProductListing(
                            title=title,
                            description=description,
                            price=price,
                            url=url,
                            source="OLX.bg",
                        )
                    )

            return products

        except requests.exceptions.RequestException as e:
            print(f"Error fetching OLX.bg content: {e}")
            return []
        except Exception as e:
            print(f"An error occurred during parsing: {e}")
            return []