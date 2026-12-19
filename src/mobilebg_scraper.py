from src.models import ProductListing
from bs4 import BeautifulSoup
import requests
import re
import time
from urllib.parse import urljoin
from concurrent.futures import ThreadPoolExecutor
from typing import List, Optional, Tuple


class MobileBGScraper:
    """
    Scraper for mobile.bg. Implements the actual HTTP request and HTML parsing logic.

    mobile.bg's search is not a free-text keyword search either: its filter is
    the form rendered inside ``div.searchForms AUTO`` (the "AUTO" vehicle
    search form), whose fields are

      - ``pubtype``      vehicle category (Автомобили и Джипове, Бусове, ...)
      - ``marka``        brand
      - ``model``        model (hidden), ``model_show`` its visible counterpart
      - ``locat``        region, ``price1`` price, ``year`` model year,
      - ``sort``         ordering, ``engine_type`` fuel, ``transmission`` gearbox,
      - condition checkboxes (new/used/damaged/parts)

    A search is therefore a brand/model selection within a category. We express
    the selection as the site's SEO-friendly (SEF) listing URLs:

        https://www.mobile.bg/obiavi/avtomobili-dzhipove/<brand-slug>[/<model-slug>][/p-N]

    Brands/models come from the category listing page's filter links (the same
    vocabulary that populates the marka/model inputs of the searchForms AUTO
    form). Pages are windows-1251 encoded, so we set the response encoding
    before parsing. Listings are ``div.item`` cards with ids starting ``ida``:
    title ``a.title``, price ``div.price``, snippet ``div.info``, seller
    location ``div.location``. We walk every page and de-duplicate by URL.
    """

    # mobile.bg paginates with /p-N (~20 listings per page). The broad category
    # exposes up to ~150 pages; we cap the walk like the other scrapers.
    MAX_PAGES = 25
    # Small pause between page requests to stay polite to the site.
    PAGE_DELAY = 0.3

    # The "Автомобили и Джипове" (cars & jeeps) category of the pubtype filter.
    CATEGORY_SLUG = "avtomobili-dzhipove"
    BASE_URL = f"https://www.mobile.bg/obiavi/{CATEGORY_SLUG}"
    # mobile.bg serves windows-1251 pages.
    ENCODING = "windows-1251"

    def __init__(self, keyword: str = None, brand: str = None, model: str = None):
        self.keyword = keyword  # kept for interface parity; mobile.bg search is brand/model driven
        self.brand = brand
        self.model = model
        print(
            f"MobileBGScraper initialized for brand: {self.brand or '(all)'}"
            f", model: {self.model or '(all)'}"
        )

    # ------------------------------------------------------------------ public

    def scrape(self, keyword: str = None, fetch_descriptions: bool = False) -> List[ProductListing]:
        """
        Main method to run the scraping process.

        The keyword argument is accepted for interface parity with the other
        scrapers but ignored: mobile.bg searches by the searchForms AUTO filter
        (category + marka + model). When ``fetch_descriptions`` is True, each
        listing's ad page is opened and its full description is stored.
        """
        print(
            f"--- Mobile.bg Scraper Execution for brand: {self.brand or '(all)'}"
            f", model: {self.model or '(all)'} ---"
        )
        listings = self._fetch_mobilebg_data()
        if fetch_descriptions:
            self._enrich_descriptions(listings)
        return listings

    def fetch_brands(self) -> List[Tuple[str, str]]:
        """Return the brand filter links of the cars category.

        The category listing page renders one link per brand (the same
        vocabulary that fills the ``marka`` input of the searchForms AUTO
        form), e.g. ``/obiavi/avtomobili-dzhipove/audi`` labelled "Audi (count)".
        Returns ``[(slug, name), ...]``.
        """
        html = self._fetch_page(self.BASE_URL)
        if html is None:
            return []
        soup = BeautifulSoup(html, "html.parser")
        return self._parse_brand_links(soup)

    def fetch_models(self, brand: str) -> List[Tuple[str, str]]:
        """Return the model filter links for one brand.

        ``brand`` may be a brand slug or display name. The brand page renders
        one link per model, e.g. ``/obiavi/avtomobili-dzhipove/audi/a4``.
        Returns ``[(slug, name), ...]``.
        """
        slug = self.slugify(brand or "")
        if not slug:
            return []
        html = self._fetch_page(f"{self.BASE_URL}/{slug}")
        if html is None:
            return []
        soup = BeautifulSoup(html, "html.parser")
        return self._parse_model_links(soup, slug)

    def build_search_url(self, brand_slug: str = None, model_slug: str = None, page: int = 1) -> str:
        """Compose the SEF results URL for the given filter slugs.

        ``page`` is only appended for page > 1, exactly like the site's own
        pagination links (``.../p-2``).
        """
        path = self.BASE_URL
        if brand_slug:
            path += "/" + brand_slug
        if model_slug:
            path += "/" + model_slug
        if page and page > 1:
            path += f"/p-{page}"
        return path

    @staticmethod
    def slugify(name: str) -> str:
        """Turn a brand/model display name into the site's SEF slug.

        'Mercedes-Benz' -> 'mercedes-benz', 'Alfa Romeo' -> 'alfa-romeo',
        'A4 Allroad'    -> 'a4-allroad'.
        """
        slug = re.sub(r"[^0-9A-Za-z]+", "-", (name or "").strip().lower())
        return slug.strip("-")

    def fetch_description(self, url: str) -> str:
        """Open an ad page and return the seller's full description.

        mobile.bg carries the ad text in ``div.text`` inside ``div.moreInfo``;
        we fall back to the ``<meta name="description">`` tag.
        """
        if not url or url == "N/A":
            return ""
        try:
            headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
            }
            response = requests.get(url, headers=headers, timeout=20)
            response.raise_for_status()
            response.encoding = self.ENCODING
            soup = BeautifulSoup(response.text, "html.parser")

            # 1. The dedicated ad-text block.
            for el in soup.find_all("div", class_="text"):
                parent_classes = " ".join(
                    c for p in el.parents for c in (p.get("class") or [])
                )
                if "moreInfo" in parent_classes:
                    text = el.get_text(" ", strip=True)
                    if text:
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

    # ----------------------------------------------------------------- helpers

    @staticmethod
    def _parse_price(text: str) -> float:
        """Convert a raw price string into a float.

        Handles the common Bulgarian/European formats seen on these marketplaces:
          '50', '74.14', '192.93'   -> '.' used as the decimal separator
          '149,99'                  -> ',' used as the decimal separator
          '4 500', '1.200,50'       -> space/'.' as thousands separator
          '12,500'                  -> ',' used as a US-style thousands separator
        Returns 0.0 when no number is present.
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
        # US-style thousands separator, e.g. '12,500' = 12500.
        if "." not in num and len(num) - last_comma - 1 == 3:
            return float(num.replace(",", ""))
        # Otherwise ',' is the decimal separator (e.g. '149,99', '1.200,50').
        return float(num.replace(".", "").replace(",", "."))

    def _fetch_page(self, url: str) -> Optional[str]:
        """Fetch a single page. Returns ``None`` on any request error.

        mobile.bg serves windows-1251, so the response encoding is forced
        before the text is read.
        """
        try:
            headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
            }
            print(f"Fetching HTML from: {url}")
            response = requests.get(url, headers=headers, timeout=20)
            response.raise_for_status()
            response.encoding = self.ENCODING
            return response.text
        except requests.exceptions.RequestException as e:
            print(f"Error fetching mobile.bg content from {url}: {e}")
            return None

    @staticmethod
    def _parse_brand_links(soup) -> List[Tuple[str, str]]:
        """Extract (slug, name) pairs from the brand filter links.

        Brand links look like ``//www.mobile.bg/obiavi/avtomobili-dzhipove/audi``
        with label text like "Audi (16491)". Pagination links (``/p-N``) are
        skipped.
        """
        pairs: List[Tuple[str, str]] = []
        seen = set()
        pattern = re.compile(
            r"(?://|https://)www\.mobile\.bg/obiavi/" + MobileBGScraper.CATEGORY_SLUG + r"/([^/?#]+)$"
        )
        for a in soup.find_all("a", href=True):
            m = pattern.match(a["href"])
            if not m:
                continue
            slug = m.group(1)
            if re.fullmatch(r"p-\d+", slug) or slug in seen:
                continue
            name = re.sub(r"\s*\(\d+\)$", "", a.get_text(" ", strip=True)).strip()
            if not name:
                continue
            seen.add(slug)
            pairs.append((slug, name))
        return pairs

    @classmethod
    def _parse_model_links(cls, soup, brand_slug: str) -> List[Tuple[str, str]]:
        """Extract (slug, name) pairs from the model filter links of a brand page.

        Model links look like ``//www.mobile.bg/obiavi/avtomobili-dzhipove/audi/a4``
        with label text like "A4 (2771)".
        """
        pairs: List[Tuple[str, str]] = []
        seen = set()
        pattern = re.compile(
            r"(?://|https://)www\.mobile\.bg/obiavi/"
            + cls.CATEGORY_SLUG + r"/" + re.escape(brand_slug) + r"/([^/?#]+)$"
        )
        for a in soup.find_all("a", href=True):
            m = pattern.match(a["href"])
            if not m:
                continue
            slug = m.group(1)
            if re.fullmatch(r"p-\d+", slug) or slug in seen:
                continue
            name = re.sub(r"\s*\(\d+\)$", "", a.get_text(" ", strip=True)).strip()
            if not name:
                continue
            seen.add(slug)
            pairs.append((slug, name))
        return pairs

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
        """Parse listing cards out of one results page.

        Each listing is a ``div.item`` whose id starts with ``ida``. Inside:
          - title:   ``a.title`` (its href is the ad URL, protocol-relative)
          - price:   ``div.price`` (e.g. '4 500 €')
          - snippet: ``div.info`` (the seller's short description)
          - location: ``div.location`` inside the seller block
        """
        soup = BeautifulSoup(html, "html.parser")
        products: List[ProductListing] = []

        containers = soup.find_all("div", id=re.compile(r"^ida"))
        if not containers:
            containers = soup.find_all("div", class_=re.compile(r"\bitem\b"))
        if not containers:
            print("No listing containers found using the current selectors.")
            return products

        for container in containers:
            # 1. Title + URL: the main ad link.
            url_tag = container.find("a", class_=re.compile(r"\btitle\b"))
            if not url_tag:
                url_tag = container.find("a", href=True)
            url = "N/A"
            if url_tag and url_tag.has_attr("href"):
                href = url_tag["href"]
                if href.startswith("//"):
                    href = "https:" + href
                url = urljoin(self.BASE_URL, href)

            title = url_tag.get_text(strip=True) if url_tag else "N/A"

            # 2. Price: the div.price block ('4 500 € Не се начислява ДДС').
            price = 0.0
            price_tag = container.find("div", class_=re.compile(r"\bprice\b"))
            if price_tag:
                price = self._parse_price(price_tag.get_text(" ", strip=True))

            # 3. Description: the seller's snippet in div.info.
            description = ""
            info_tag = container.find("div", class_=re.compile(r"\binfo\b"))
            if info_tag:
                description = info_tag.get_text(" ", strip=True)
            if not description:
                description = "No description available."

            if title != "N/A":
                products.append(
                    ProductListing(
                        title=title,
                        description=description,
                        price=price,
                        url=url,
                        source="Mobile.bg",
                    )
                )

        return products

    def _enrich_descriptions(self, listings: List[ProductListing]) -> None:
        """Fetch each ad page and replace its thin description with the full
        seller text. Uses a small thread pool to keep it fast."""
        if not listings:
            return
        print(f"Opening {len(listings)} mobile.bg ad page(s) for full descriptions...")

        def work(listing):
            listing.description = self.fetch_description(listing.url) or listing.description

        with ThreadPoolExecutor(max_workers=5) as pool:
            list(pool.map(work, listings))

    def _fetch_mobilebg_data(self) -> List[ProductListing]:
        """Fetch and parse every page of the brand/model filtered results."""
        # Resolve the shared-selector names to mobile.bg SEF slugs.
        brand_slug = self.slugify(self.brand) if self.brand else None
        if self.brand and not brand_slug:
            print(
                f"Mobile.bg: cannot slugify brand '{self.brand}'; searching all brands."
            )
        model_slug = self.slugify(self.model) if self.model else None
        if self.model and brand_slug and not model_slug:
            print(
                f"Mobile.bg: cannot slugify model '{self.model}'; searching all models."
            )

        listings: List[ProductListing] = []
        seen: set = set()
        page = 1

        while page <= self.MAX_PAGES:
            page_url = self.build_search_url(brand_slug, model_slug, page)
            html = self._fetch_page(page_url)
            if html is None:
                # A failed page should not discard the pages we already have.
                break

            try:
                page_listings = self._parse_listings(html)
            except Exception as e:  # noqa: BLE001 — a bad page should not kill the run
                print(f"An error occurred while parsing Mobile.bg page {page}: {e}")
                break

            if not page_listings:
                print(f"Mobile.bg page {page} returned no listings; stopping.")
                break

            added = self._extend_unique(listings, page_listings, seen)
            print(
                f"Mobile.bg page {page}: {len(page_listings)} listing(s), "
                f"{added} new (total {len(listings)})."
            )

            # Results can repeat between pages; stop as soon as a page adds
            # nothing new.
            if added == 0:
                print("Mobile.bg pagination produced no new listings; stopping.")
                break

            page += 1
            if page <= self.MAX_PAGES:
                time.sleep(self.PAGE_DELAY)

        print(f"Mobile.bg: collected {len(listings)} unique listing(s).")
        return listings