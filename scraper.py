"""
Product Scraper — orchestrator.

``ProductScraper`` takes a search keyword and a set of target marketplaces,
runs the appropriate marketplace scraper for each, aggregates the results,
prints a console summary, and exports everything to a CSV file.

The actual scraping logic lives in the ``src`` package:
  - src.olxbg_scraper.OLXBGScraper
  - src.bazar_scraper.BazarScraper
  - src.facebook_scraper.FacebookScraper
  - src.carsbg_scraper.CarsBGScraper   (brand/model chip search)
  - src.mobilebg_scraper.MobileBGScraper (brand/model search-form search)

The two car marketplaces search by vehicle brand/model (their filter UIs)
rather than a free-text keyword, so ProductScraper also accepts optional
``brand``/``model`` arguments that are passed to those two scrapers only.

When the car marketplaces are part of a run, the keyword-based markets
(OLXbg / Bazarbg / Facebook) search with the vehicle brand/model selection
(e.g. ``Audi A4``) instead of the plain keyword — see ``_keyword_for``.
"""

import csv
import os
from typing import List, Optional, Set

from src.models import ProductListing
from src.olxbg_scraper import OLXBGScraper
from src.bazar_scraper import BazarScraper
from src.facebook_scraper import FacebookScraper
from src.carsbg_scraper import CarsBGScraper
from src.mobilebg_scraper import MobileBGScraper

CSV_FIELDNAMES = ["title", "description", "price", "url", "source"]

# Markets whose search UI is the vehicle brand/model filter (cars.bg chip sets,
# mobile.bg searchForms AUTO) rather than a free-text keyword.
CAR_MARKETS = {"Carsbg", "Mobilebg"}


def export_listings_to_csv(listings: List[ProductListing], output_file: str) -> str:
    """Write a list of ProductListing objects to a CSV file and return the path.

    Shared by the orchestrator and the GUI so both produce identical output.
    """
    with open(output_file, mode="w", newline="", encoding="utf-8") as csvfile:
        writer = csv.DictWriter(csvfile, fieldnames=CSV_FIELDNAMES)
        writer.writeheader()
        for listing in listings:
            writer.writerow(listing.__dict__)
    return output_file


class ProductScraper:
    """Coordinates the marketplace scrapers and exports the combined results."""

    def __init__(
        self,
        keyword: str,
        search_markets: Set[str],
        output_file: str = None,
        description_keywords: List[str] = None,
        brand: str = None,
        model: str = None,
    ):
        self.keyword = keyword
        self.search_markets = search_markets  # e.g. {"Facebook", "OLXbg", "Bazarbg"}
        # Vehicle brand/model used by the car marketplaces (cars.bg, mobile.bg),
        # whose search UIs are brand/model filters rather than keyword search.
        self.brand = brand
        self.model = model
        # Extra terms a listing's description should contain (case-insensitive).
        # Empty/None means "no description filtering".
        self.description_keywords = [
            k.strip() for k in (description_keywords or []) if k and k.strip()
        ]
        self.results: List[ProductListing] = []
        self.output_file = output_file or os.path.join(os.getcwd(), "listings_output.csv")
        print(f"\U0001F680 Scraper initialized with keyword: '{self.keyword}'")
        print(f"\U0001F310 Markets configured for search: {', '.join(sorted(self.search_markets))}")
        if self.brand or self.model:
            print(
                f"\U0001F697 Vehicle search (cars.bg / mobile.bg): "
                f"brand '{self.brand or '(all)'}', model '{self.model or '(all)'}'"
            )
        if self.description_keywords:
            print(f"\U0001F50D Description keywords filter: {', '.join(self.description_keywords)}")
        if self.search_markets & CAR_MARKETS and (self.brand or self.model):
            print(
                f"\U0001F697 OLXbg/Bazarbg keyword becomes the vehicle selection: "
                f"'{self.vehicle_keyword()}'"
            )

    def vehicle_keyword(self) -> str:
        """The brand/model selection as a single search keyword, e.g. 'Audi A4'.

        Empty when neither brand nor model was chosen.
        """
        return " ".join(part for part in (self.brand, self.model) if part)

    def _keyword_for(self, market: str) -> str:
        """Search keyword used for one market.

        The car marketplaces (cars.bg / mobile.bg) search by the brand/model
        selection instead of a keyword. When they are part of the run, the
        keyword-based markets (OLXbg / Bazarbg / Facebook) search with that
        same brand/model selection (e.g. 'Audi A4') instead of the plain
        keyword. Without car markets every market uses ``self.keyword``.
        """
        if market in CAR_MARKETS:
            # The car scrapers ignore the keyword; they use brand/model.
            return self.keyword
        if self.search_markets & CAR_MARKETS and (self.brand or self.model):
            return self.vehicle_keyword()
        return self.keyword

    def run(self) -> List[ProductListing]:
        """Scrape every configured market and export the results to CSV."""
        print("\n--- Starting product scraping process... ---")

        # Map of market name -> scraper factory. Only configured markets run.
        scrapers = {
            "Facebook": lambda: FacebookScraper(self._keyword_for("Facebook")),
            "OLXbg": lambda: OLXBGScraper(self._keyword_for("OLXbg")),
            "Bazarbg": lambda: BazarScraper(self._keyword_for("Bazarbg")),
            "Carsbg": lambda: CarsBGScraper(self.keyword, brand=self.brand, model=self.model),
            "Mobilebg": lambda: MobileBGScraper(self.keyword, brand=self.brand, model=self.model),
        }

        # Fetch full ad-page descriptions only when we need them (description
        # keyword filtering), to avoid unnecessary detail-page requests.
        fetch_desc = bool(self.description_keywords)

        for market in sorted(self.search_markets):
            factory = scrapers.get(market)
            if factory is None:
                print(f"\u26A0\uFE0F  Unknown market '{market}' — skipping.")
                continue
            self._run_market(factory(), market, fetch_descriptions=fetch_desc)

        # Apply the description-keyword filter (if any) before summarising/exporting.
        if self.description_keywords:
            before = len(self.results)
            self.results = [l for l in self.results if self._description_matches(l)]
            print(
                f"\U0001F50D Description filter kept {len(self.results)} of {before} listings."
            )

        self._print_summary()
        self.export_to_csv()
        return self.results

    def _description_matches(self, listing: ProductListing) -> bool:
        """True if the listing's description contains any of the filter keywords."""
        if not self.description_keywords:
            return True
        desc = (listing.description or "").lower()
        return any(k.lower() in desc for k in self.description_keywords)

    def _run_market(self, scraper, market: str, fetch_descriptions: bool = False) -> None:
        """Run a single marketplace scraper and extend the results (with fallback)."""
        print(f"\n>>> Scraping market: {market}")
        try:
            listings = scraper.scrape(
                self.keyword, fetch_descriptions=fetch_descriptions
            )
        except Exception as e:  # noqa: BLE001 — keep the run alive on any scraper failure
            print(f"Error during {market} scraping: {e}. Using fallback data.")
            listings = []

        if listings:
            self.results.extend(listings)
            print(f"Scraped {len(listings)} listing(s) from {market}.")
        else:
            # No listings returned — record a clearly-labelled fallback entry so the
            # market is still represented in the output. For the car marketplaces
            # the search label is the brand/model rather than the keyword.
            if market in CAR_MARKETS:
                label = " ".join(
                    p for p in (self.brand or "all brands", self.model or "") if p
                )
            else:
                label = self._keyword_for(market)
            self.results.append(
                ProductListing(
                    title=f"Fallback {market} listing for '{label}'",
                    description="No live listings could be scraped for this market.",
                    price=0.0,
                    url="N/A",
                    source=market,
                )
            )
            print(f"No live listings from {market}; added a fallback entry.")

    def _print_summary(self) -> None:
        """Print a visual summary of the scraping run."""
        print("\n=========================================")
        print("\u2705 Scraping COMPLETE: Final Summary")
        if not self.results:
            print("\U0001F494 RESULT: No listings were successfully scraped!")
            return

        print(f"\u2728 RESULT: Total listings found: {len(self.results)}")

        # Breakdown per source.
        by_source: dict = {}
        for listing in self.results:
            by_source[listing.source] = by_source.get(listing.source, 0) + 1
        for source, count in sorted(by_source.items()):
            print(f"   - {source}: {count}")

        # Display the first 3 listings as a visual preview.
        print("\n--- Top 3 Listings Preview ---")
        for i, listing in enumerate(self.results[:3]):
            print(f"#{i + 1}: [{listing.source}] {listing.title}")
            print(f"    - Price: {listing.price:,.2f} | URL: {listing.url}")
            desc = listing.description
            print(f"    - Desc: {desc[:50] + '...' if len(desc) > 50 else desc}")
        print("-----------------------------------------")

    def export_to_csv(self) -> None:
        """Write the collected listings to the output CSV file."""
        if not self.results:
            print("No listings found to export.")
            return
        export_listings_to_csv(self.results, self.output_file)
        print(f"Data successfully exported to {self.output_file}")


if __name__ == "__main__":
    # Simple demo run so `python scraper.py` does something useful.
    scraper = ProductScraper(
        keyword="graphics cards",
        search_markets={"OLXbg", "Bazarbg", "Carsbg", "Mobilebg"},
        brand="Audi",
        model="A4",
    )
    scraper.run()