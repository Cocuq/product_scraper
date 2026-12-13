from dataclasses import dataclass

@dataclass
class ProductListing:
    # Required fields must be listed first, without default values.
    title: str
    url: str
    # Optional fields with default values can come later.
    price: float = 0.00
    description: str = ""
    source: str = "Unknown"