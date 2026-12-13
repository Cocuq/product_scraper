from src.models import ProductListing
from typing import List


class FacebookScraper:
    def __init__(self, keyword: str):
        self.keyword = keyword
        print(f"FacebookScraper initialized for keyword: {self.keyword}")

    def scrape(self, keyword: str, fetch_descriptions: bool = False) -> List[ProductListing]:
        # Placeholder for Facebook scraping logic.
        # Requires setup with Selenium/Browser Automation and session handling.
        # `fetch_descriptions` is accepted for signature parity with the other
        # scrapers; it has no effect until a real implementation exists.
        print(f"--- Facebook Scraper Execution ---")
        print(f"Skipping Facebook for keyword '{keyword}': actual implementation is pending due to authentication/anti-bot complexities.")
        return []
