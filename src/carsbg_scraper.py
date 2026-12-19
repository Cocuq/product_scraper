from src.models import ProductListing
from bs4 import BeautifulSoup
import requests
import re
import time
from urllib.parse import urljoin
from concurrent.futures import ThreadPoolExecutor
from typing import List, Optional, Tuple


class CarsBGScraper:
    """
    Scraper for cars.bg. Implements the actual HTTP request and HTML parsing logic.

    cars.bg does not have a free-text keyword search: its search UI is built from
    Material chip filter groups rendered on the results page
    (``https://www.cars.bg/carslist.php``). Every group carries the class
    ``mdc-chip-set mdc-chip-set--choice`` and exposes one filter facet as a
    named input:

      - ``typeoffer``    vehicle type (cars, vans, motors, trucks, ...)
      - ``categoryId``   body style (sedan, hatchback, estate, coupe, ...)
      - ``brandId``      brand — radio chips with numeric ids (e.g. 8 = Audi)
      - ``models[]``     models — checkbox chips loaded from ``carmodel.php``
      - ``fuelId[]``     fuel type, ``gearId`` gearbox, ``last`` listing age,
      - ``conditions[]`` new/used/damaged/parts, ``company_type[]`` seller type,
      - ``colorId`` colour, ``doorId`` doors, ``e[]`` equipment, ``steering_wheel``

    A search is therefore a brand/model selection, not a keyword. We build the
    results URL from the chosen brand/model ids (``carslist.php?brandId=<id>
    &models[]=<id>&page=<n>``), walk every page, and de-duplicate by URL.

    Brand names are resolved case-insensitively with a small alias map so the
    shared GUI selector can use one spelling for both car marketplaces.
    """

    # cars.bg paginates with &page=N (~20 offers per page); cap the walk.
    MAX_PAGES = 25
    # Small pause between page requests to stay polite to the site.
    PAGE_DELAY = 0.3

    BASE_URL = "https://www.cars.bg/carslist.php"
    MODEL_URL = "https://www.cars.bg/carmodel.php"

    # Spellings the GUI/other sites may use -> canonical cars.bg chip label.
    BRAND_ALIASES = {
        "volkswagen": "VW",
        "mercedes": "Mercedes-Benz",
        "ssangyong": "Ssangyong",
        "rolls-royce": "Rolls Royce",
        "great-wall": "Great wall",
        "lynk & co": "Lynk and Co",
        "lynkco": "Lynk and Co",
        "dr automobiles": "DR",
        "asia": "Asia Motors",
        "ваз": "Lada",
    }

    def __init__(self, keyword: str = None, brand: str = None, model: str = None):
        self.keyword = keyword  # kept for interface parity; cars.bg search is brand/model driven
        self.brand = brand
        self.model = model
        # Instance cache of the brand chips so repeated fetch_models() calls
        # (e.g. from the GUI) don't re-fetch carslist.php every time.
        self._brands_cache: Optional[List[Tuple[str, str]]] = None
        print(
            f"CarsBGScraper initialized for brand: {self.brand or '(all)'}"
            f", model: {self.model or '(all)'}"
        )

    # ------------------------------------------------------------------ public

    def scrape(self, keyword: str = None, fetch_descriptions: bool = False) -> List[ProductListing]:
        """
        Main method to run the scraping process.

        The keyword argument is accepted for interface parity with the other
        scrapers but ignored: cars.bg searches by brand/model chips. When
        ``fetch_descriptions`` is True, each listing's offer page is opened and
        its full description is stored on the listing.
        """
        print(
            f"--- Cars.bg Scraper Execution for brand: {self.brand or '(all)'}"
            f", model: {self.model or '(all)'} ---"
        )
        listings = self._fetch_carsbg_data()
        if fetch_descriptions:
            self._enrich_descriptions(listings)
        return listings

    def fetch_brands(self) -> List[Tuple[str, str]]:
        """Return the brand chips from the ``mdc-chip-set`` filter on carslist.php.

        Each brand chip is a radio input named ``brandId``; the visible label is
        the nested ``<label for=...>``. Returns ``[(id, name), ...]`` (id "0" is
        the "Всички"/All chip). The result is cached on the instance.
        """
        if self._brands_cache is not None:
            return self._brands_cache
        html = self._fetch_page(self.BASE_URL)
        if html is None:
            return []
        soup = BeautifulSoup(html, "html.parser")
        self._brands_cache = self._parse_brand_chips(soup)
        return self._brands_cache

    def fetch_models(self, brand: str) -> List[Tuple[str, str]]:
        """Return the model chips for a brand.

        ``brand`` may be a cars.bg brand id or a brand name (resolved via
        ``fetch_brands``). Model chips are checkbox inputs named ``models[]``,
        served by ``carmodel.php?brandId=<id>``. The "Всички" (id 0) chip is
        dropped; an empty/None model means "all models".
        """
        brand_id = self._as_brand_id(brand)
        if brand_id is None:
            print(f"Cars.bg: cannot resolve brand '{brand}'; using all brands.")
            return []
        html = self._fetch_page(f"{self.MODEL_URL}?brandId={brand_id}")
        if html is None:
            return []
        soup = BeautifulSoup(html, "html.parser")
        pairs = self._parse_model_chips(soup)
        return [(mid, name) for mid, name in pairs if mid != "0"]

    def build_search_url(self, brand_id: str, model_id: str = None, page: int = 1) -> str:
        """Compose the results URL for the given filter ids.

        Mirrors the form the site's chip filters submit
        (``brandId``/``models[]`` query params); ``page`` is only appended for
        page > 1, exactly like the site's own pagination links.
        """
        parts = []
        if brand_id:
            parts.append(f"brandId={brand_id}")
        if model_id:
            parts.append("models%5B%5D=" + str(model_id))
        if page and page > 1:
            parts.append(f"page={page}")
        return self.BASE_URL + ("?" + "&".join(parts) if parts else "")

    def fetch_description(self, url: str) -> str:
        """Open an offer page and return the seller's full description.

        cars.bg puts the ad text in the ``<meta name="description">`` tag.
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

            meta = soup.find("meta", attrs={"name": "description"})
            if meta and meta.get("content"):
                return meta["content"].strip()
            return ""
        except requests.exceptions.RequestException:
            return ""
        except Exception:  # noqa: BLE001 — a bad detail page should not break the run
            return ""

    # ----------------------------------------------------------------- helpers

    @staticmethod
    def _parse_price(text: str) -> float:
        """Convert a raw price string into a float.

        Handles the common Bulgarian/European formats seen on these marketplaces:
          '50', '74.14', '192.93'   -> '.' used as the decimal separator
          '149,99'                  -> ',' used as the decimal separator
          '4 400', '1.200,50'       -> space/'.' as thousands separator
          '2,399' (cars.bg cards)   -> ',' used as a US-style thousands separator
        Returns 0.0 when no number is present (e.g. 'По договаряне').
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
            # '.' is the decimal separator (e.g. '74.14'); ',' is thousands.
            return float(num.replace(",", ""))
        # A comma with exactly three digits after it (and no '.') is a
        # US-style thousands separator, e.g. cars.bg's '2,399' = 2399.
        if "." not in num and len(num) - last_comma - 1 == 3:
            return float(num.replace(",", ""))
        # Otherwise ',' is the decimal separator (e.g. '149,99', '1.200,50').
        return float(num.replace(".", "").replace(",", "."))

    def _resolve_brand_id(self, name: str) -> Optional[str]:
        """Map a brand display name to its cars.bg chip id.

        Tries an exact match against the chip labels first, then a
        case-insensitive/alias-normalised match. Returns ``None`` when the
        brand is unknown to cars.bg.
        """
        if not name:
            return None
        chips = self.fetch_brands()
        # Exact match.
        for bid, bname in chips:
            if bname == name:
                return bid
        norm = self._normalize(name)
        for bid, bname in chips:
            if self._normalize(bname) == norm:
                return bid
        # Alias map (e.g. 'Volkswagen' -> 'VW', 'Mercedes' -> 'Mercedes-Benz').
        for key in {norm, norm.replace(" ", "-")}:
            alias = self.BRAND_ALIASES.get(key)
            if alias:
                for bid, bname in chips:
                    if self._normalize(bname) == self._normalize(alias):
                        return bid
        return None

    def _as_brand_id(self, brand: str) -> Optional[str]:
        """Accept either a numeric brand id or a brand name."""
        if not brand:
            return None
        if str(brand).isdigit():
            return str(brand)
        return self._resolve_brand_id(str(brand))

    @staticmethod
    def _normalize(name: str) -> str:
        return re.sub(r"\s+", " ", (name or "").strip().lower())

    def _resolve_model_id(self, brand_id: str, name: str) -> Optional[str]:
        """Map a model display name to its cars.bg chip id within a brand."""
        if not name:
            return None
        chips = self.fetch_models(brand_id)
        for mid, mname in chips:
            if mname == name:
                return mid
        norm = self._normalize(name)
        for mid, mname in chips:
            if self._normalize(mname) == norm:
                return mid
        return None

    def _fetch_page(self, url: str) -> Optional[str]:
        """Fetch a single page. Returns ``None`` on any request error."""
        try:
            headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
            }
            print(f"Fetching HTML from: {url}")
            response = requests.get(url, headers=headers, timeout=20)
            response.raise_for_status()
            return response.text
        except requests.exceptions.RequestException as e:
            print(f"Error fetching cars.bg content from {url}: {e}")
            return None

    @staticmethod
    def _chip_groups(soup) -> List:
        """All ``mdc-chip-set--choice`` filter groups on the page."""
        return soup.find_all(class_=re.compile(r"mdc-chip-set--choice"))

    @classmethod
    def _parse_brand_chips(cls, soup) -> List[Tuple[str, str]]:
        """Extract (id, name) pairs from the brandId chip group.

        The brand filter is a ``mdc-chip-set--choice`` group whose chips are
        radio inputs named ``brandId``; each chip carries a nested label.
        """
        for group in cls._chip_groups(soup):
            inputs = group.find_all("input", attrs={"name": "brandId"})
            if not inputs:
                continue
            pairs = []
            seen = set()
            for inp in inputs:
                bid = inp.get("value")
                if bid is None or bid in seen:
                    continue
                seen.add(bid)
                label = soup.find("label", attrs={"for": inp.get("id")})
                name = label.get_text(" ", strip=True) if label else ""
                pairs.append((bid, name))
            return pairs
        return []

    @classmethod
    def _parse_model_chips(cls, soup) -> List[Tuple[str, str]]:
        """Extract (id, name) pairs from the models[] chip group (carmodel.php)."""
        for group in cls._chip_groups(soup):
            inputs = group.find_all("input", attrs={"name": "models[]"})
            if not inputs:
                continue
            pairs = []
            seen = set()
            for inp in inputs:
                mid = inp.get("value")
                if mid is None or mid in seen:
                    continue
                seen.add(mid)
                label = soup.find("label", attrs={"for": inp.get("id")})
                name = label.get_text(" ", strip=True) if label else ""
                pairs.append((mid, name))
            return pairs
        return []

    @staticmethod
    def _listing_key(listing: ProductListing) -> str:
        """Stable identity for de-duplicating listings across pages."""
        if listing.url and listing.url != "N/A":
            return listing.url
        return f"{listing.source}|{listing.title}"

    @classmethod
    def _extend_unique(
        cls, target: List[ProductListing], candidates: List[ProductListing], seen: set
    ) -> int:
        """Append listings not already in ``seen`` and return how many were new."""
        added = 0
        for listing in candidates:
            key = cls._listing_key(listing)
            if key in seen:
                continue
            seen.add(key)
            target.append(listing)
            added += 1
        return added

    def _parse_listings(self, html: str) -> List[ProductListing]:
        """Parse offer cards out of one results page.

        Each listing is a ``div.offer-item`` (Material card). Inside:
          - title:   ``h5.card__title``
          - price:   ``h6`` whose class contains ``price`` (e.g. '4 400 EUR')
          - link:    the anchor whose href contains ``/offer/``
          - snippet: ``div.card__secondary`` (the longer of the two secondary
                     lines carries the seller's short description)
          - footer:  ``div.card__footer`` (seller type + location)
        """
        soup = BeautifulSoup(html, "html.parser")
        products: List[ProductListing] = []

        containers = soup.find_all("div", class_=re.compile(r"\boffer-item\b"))
        if not containers:
            print("No offer-item containers found using the current selectors.")
            return products

        for container in containers:
            # 1. URL: the main detail link (contains /offer/ on cars.bg).
            url_tag = container.find("a", href=re.compile(r"/offer/"))
            if not url_tag:
                url_tag = container.find("a", href=True)
            url = (
                urljoin(self.BASE_URL, url_tag["href"])
                if url_tag and url_tag.has_attr("href")
                else "N/A"
            )

            # 2. Title: the headline5 card title.
            title_tag = container.find("h5", class_=re.compile(r"card__title")) or container.find("h5")
            title = title_tag.get_text(strip=True) if title_tag else "N/A"

            # 3. Price: the element whose class contains 'price'.
            price = 0.0
            price_tag = container.find(class_=re.compile(r"price"))
            if price_tag:
                price = self._parse_price(price_tag.get_text(strip=True))

            # 4. Description: the longer card__secondary line (the seller
            #    snippet), falling back to any secondary text.
            description = ""
            secondaries = container.find_all("div", class_=re.compile(r"card__secondary"))
            if secondaries:
                description = max(
                    (s.get_text(" ", strip=True) for s in secondaries),
                    key=len,
                    default="",
                )
            if not description:
                description = "No description available."

            if title != "N/A":
                products.append(
                    ProductListing(
                        title=title,
                        description=description,
                        price=price,
                        url=url,
                        source="Cars.bg",
                    )
                )

        return products

    def _enrich_descriptions(self, listings: List[ProductListing]) -> None:
        """Fetch each offer page and replace its thin description with the full
        seller text. Uses a small thread pool to keep it fast."""
        if not listings:
            return
        print(f"Opening {len(listings)} cars.bg offer page(s) for full descriptions...")

        def work(listing):
            listing.description = self.fetch_description(listing.url) or listing.description

        with ThreadPoolExecutor(max_workers=5) as pool:
            list(pool.map(work, listings))

    def _fetch_carsbg_data(self) -> List[ProductListing]:
        """Fetch and parse every page of the brand/model filtered results."""
        # Resolve the shared-selector names to cars.bg chip ids.
        brand_id = None
        if self.brand:
            brand_id = self._as_brand_id(self.brand)
            if brand_id is None:
                print(
                    f"Cars.bg: brand '{self.brand}' not found among the chip "
                    f"filter brands; searching all brands."
                )
        model_id = None
        if self.model and brand_id:
            model_id = self._resolve_model_id(brand_id, self.model)
            if model_id is None:
                print(
                    f"Cars.bg: model '{self.model}' not found for brand "
                    f"'{self.brand}'; searching all models of the brand."
                )

        listings: List[ProductListing] = []
        seen: set = set()
        page = 1

        while page <= self.MAX_PAGES:
            page_url = self.build_search_url(brand_id, model_id, page)
            html = self._fetch_page(page_url)
            if html is None:
                # A failed page should not discard the pages we already have.
                break

            try:
                page_listings = self._parse_listings(html)
            except Exception as e:  # noqa: BLE001 — a bad page should not kill the run
                print(f"An error occurred while parsing Cars.bg page {page}: {e}")
                break

            if not page_listings:
                print(f"Cars.bg page {page} returned no listings; stopping.")
                break

            added = self._extend_unique(listings, page_listings, seen)
            print(
                f"Cars.bg page {page}: {len(page_listings)} listing(s), "
                f"{added} new (total {len(listings)})."
            )

            # Results can repeat between pages; stop as soon as a page adds
            # nothing new.
            if added == 0:
                print("Cars.bg pagination produced no new listings; stopping.")
                break

            page += 1
            if page <= self.MAX_PAGES:
                time.sleep(self.PAGE_DELAY)

        print(f"Cars.bg: collected {len(listings)} unique listing(s).")
        return listings