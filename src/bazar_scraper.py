from src.models import ProductListing
from bs4 import BeautifulSoup
import requests
import re
from urllib.parse import urljoin
from concurrent.futures import ThreadPoolExecutor
from typing import List


class BazarScraper:
    """
    Scraper for Bazar.bg. Implements the actual HTTP request and HTML parsing logic.

    The live Bazar.bg search page (``/obiavi?q=...``) renders each listing inside a
    container whose class matches ``listItemContainer`` (or ``listItemContainerV2``).
    Inside each container:
      - the title is in an element with class ``item-name`` (or the ``listItemLink`` anchor)
      - the price is in an element whose class contains ``price`` (e.g. ``8€``, ``149,99€``)
      - the detail link is an ``<a>`` pointing at ``/obiava-<id>/...``
    """

    def __init__(self, keyword: str):
        self.keyword = keyword
        # Bazar.bg search endpoint. The keyword is URL-encoded with '+'.
        self.base_url = f"https://www.bazar.bg/obiavi?q={keyword.replace(' ', '+')}"
        print(f"BazarScraper initialized for keyword: {self.keyword}")

    def scrape(self, keyword: str, fetch_descriptions: bool = False) -> List[ProductListing]:
        """
        Main method to run the scraping process.

        When ``fetch_descriptions`` is True, each listing's ad page is opened and
        its full product description is stored on the listing.
        """
        self.keyword = keyword
        print(f"--- Bazar.bg Scraper Execution for keyword: {self.keyword} ---")
        listings = self._fetch_bazar_data(self.keyword)
        if fetch_descriptions:
            self._enrich_descriptions(listings)
        return listings

    def fetch_description(self, url: str) -> str:
        """Open a listing's ad page and return its full product description.

        Bazar.bg carries the ad text in the ``<meta name="description">`` tag; we
        also look for a dedicated description block and fall back to the meta tag.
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

            # 1. A dedicated description block, if present.
            for el in soup.select("[class*=description], [id*=description]"):
                text = el.get_text(" ", strip=True)
                if text and len(text) > 20:
                    return text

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
        print(f"Opening {len(listings)} Bazar ad page(s) for full descriptions...")

        def work(listing):
            listing.description = self.fetch_description(listing.url) or listing.description

        with ThreadPoolExecutor(max_workers=5) as pool:
            list(pool.map(work, listings))

    @staticmethod
    def _parse_price(text: str) -> float:
        """Convert a raw price string into a float.

        Handles the common Bulgarian/European formats seen on these marketplaces:
          '28', '74.14', '192.93'   -> '.' used as the decimal separator
          '149,99'                  -> ',' used as the decimal separator
          '1 200', '1.200,50'       -> space/'.' as thousands separator
        Returns 0.0 when no number is present (e.g. 'Договаряне' = negotiable).
        """
        if not text:
            return 0.0
        m = re.search(r"\d[\d.,\s]*", text)
        if not m:
            return 0.0
        num = m.group(0).replace(" ", "")
        last_dot = num.rfind(".")
        last_comma = num.rfind(",")
        if last_dot == -1 and last_comma == -1:
            return float(num)
        if last_dot > last_comma:
            return float(num.replace(",", ""))
        return float(num.replace(".", "").replace(",", "."))

    def _fetch_bazar_data(self, keyword: str) -> List[ProductListing]:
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

            # --- Primary selector: listing containers on Bazar.bg ---
            listing_containers = soup.find_all(
                attrs={"class": re.compile(r"listItemContainer")}
            )

            # --- Fallback: generic product-card patterns ---
            if not listing_containers:
                listing_containers = soup.find_all(
                    ["div", "li", "article"],
                    class_=re.compile(r"listing-item|product-card|item-row|item-card"),
                )

            if not listing_containers:
                print("No listing containers found using the current selectors. Returning empty list.")
                return []

            print(f"Found {len(listing_containers)} potential listing containers.")

            for container in listing_containers:
                # 2. URL: the detail link (Bazar.bg uses /obiava-<id>/...).
                url_tag = container.find("a", href=re.compile(r"obiava-"))
                if not url_tag:
                    url_tag = container.find("a", href=True)
                url = (
                    urljoin(self.base_url, url_tag["href"])
                    if url_tag and url_tag.has_attr("href")
                    else "N/A"
                )

                # 1. Title: prefer the link's clean 'title' attribute, then the
                #    dedicated span.title element, then any heading as a fallback.
                #    (Avoid div.title, whose text concatenates title+location+date+price.)
                title = "N/A"
                if url_tag and url_tag.get("title"):
                    title = url_tag["title"].strip()
                if title == "N/A":
                    title_span = container.find("span", class_="title")
                    if title_span:
                        title = title_span.get_text(strip=True)
                if title == "N/A":
                    heading = container.find(["h2", "h3", "h4"])
                    if heading:
                        title = heading.get_text(strip=True)

                # 3. Price: element whose class contains 'price' (e.g. '8 €').
                price_tag = container.find(attrs={"class": re.compile(r"price", re.I)})
                price = self._parse_price(price_tag.get_text(strip=True)) if price_tag else 0.0

                # 4. Description: Bazar search cards expose location and date spans;
                #    combine them into a useful description. Fall back to a generic
                #    description/content node or a short paragraph if present.
                desc_parts = []
                location_tag = container.find(attrs={"class": re.compile(r"location", re.I)})
                date_tag = container.find(attrs={"class": re.compile(r"\bdate\b", re.I)})
                if location_tag:
                    loc = location_tag.get_text(strip=True)
                    if loc:
                        desc_parts.append(loc)
                if date_tag:
                    dt = date_tag.get_text(strip=True)
                    if dt:
                        desc_parts.append(dt)
                if desc_parts:
                    description = " · ".join(desc_parts)
                else:
                    description = "No description available."
                    desc_tag = container.find(
                        attrs={"class": re.compile(r"description|content|details", re.I)}
                    )
                    if desc_tag:
                        description = desc_tag.get_text(strip=True)
                    else:
                        for p in container.find_all("p"):
                            text = p.get_text(strip=True)
                            if text and len(text) < 200:
                                description = text
                                break

                if title != "N/A":
                    products.append(
                        ProductListing(
                            title=title,
                            description=description,
                            price=price,
                            url=url,
                            source="Bazar.bg",
                        )
                    )

            return products

        except requests.exceptions.RequestException as e:
            print(f"Error fetching Bazar.bg content: {e}")
            return []
        except Exception as e:
            print(f"An error occurred during parsing: {e}")
            return []