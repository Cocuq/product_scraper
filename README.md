# Product Scraper

A Python web scraper that collects product listings from popular Bulgarian/Balkan
online marketplaces — **OLX.bg**, **Bazar.bg**, **Facebook Marketplace**, **cars.bg**
and **mobile.bg** — and exports the results to a CSV file. It ships with both a
**command-line orchestrator** and a **graphical interface (GUI)** built with tkinter.

## Features

- Scrape multiple marketplaces in one run (OLX.bg, Bazar.bg, Facebook Marketplace,
  cars.bg, mobile.bg).
- The two car marketplaces search by **vehicle brand/model** instead of a keyword:
  cars.bg's filter is its `mdc-chip-set mdc-chip-set--choice` chip groups on
  `carslist.php`, mobile.bg's is its `searchForms AUTO` search form (category +
  marka + model). The GUI exposes shared brand/model dropdowns fed from both sites.
- When cars.bg and/or mobile.bg are selected, **OLX.bg and Bazar.bg search with the
  brand/model from the dropdown** (e.g. `Audi A4`) as their keyword, so one run
  compares the same vehicle across all five marketplaces.
- Walk **every results page** each marketplace exposes (up to its 25-page cap) instead
  of only the first page, and de-duplicate listings by URL.
- Robust price parsing that handles both `.` and `,` decimal conventions
  (e.g. `74.14 €`, `149,99€`, `1 200 лв.`) as well as US-style comma thousands
  (e.g. cars.bg's `2,399EUR`).
- Clean titles, prices, descriptions, and detail URLs extracted from live HTML.
- Graceful fallbacks: a marketplace that fails or returns nothing still produces a
  labelled entry instead of crashing the run.
- CSV export of all collected listings.
- A desktop GUI with a live activity log, a sortable results table, and one-click
  CSV export — scraping runs in a background thread so the window stays responsive.
- A stdlib-only unit test suite (no pytest required).

## Project Structure

```
product_scraper/
├── gui.py                  # tkinter GUI front-end (the visual interface)
├── scraper.py              # CLI orchestrator — ProductScraper + CSV export helper
├── test_scraper.py         # Unit tests (stdlib unittest)
├── requirements.txt        # Python dependencies
├── listings_output.csv     # Default CSV output written by a scrape
├── data/                   # (Empty) Directory reserved for raw/intermediate data
├── venv/                   # Python virtual environment
└── src/
    ├── models.py           # ProductListing dataclass
    ├── olxbg_scraper.py    # OLXBGScraper — scrapes OLX.bg
    ├── bazar_scraper.py    # BazarScraper — scrapes Bazar.bg
    ├── facebook_scraper.py # FacebookScraper — placeholder (see Notes)
    ├── carsbg_scraper.py   # CarsBGScraper — scrapes cars.bg (chip-set filters)
    └── mobilebg_scraper.py # MobileBGScraper — scrapes mobile.bg (searchForms AUTO)
```

## Installation

1. (Optional but recommended) create and activate a virtual environment:

   ```bash
   python -m venv venv
   source venv/bin/activate        # Windows: venv\Scripts\activate
   ```

2. Install the dependencies:

   ```bash
   pip install -r requirements.txt
   ```

The GUI uses **tkinter**, which is bundled with most Python installations. On Linux
you may need the system package (e.g. `sudo apt install python3-tk`).

## Packaging — click-to-run (standalone executable)

To make the app launch by double-clicking (no venv, no console), bundle it with
PyInstaller:

```bash
pip install pyinstaller
python build.py
```

`build.py` runs PyInstaller with `--windowed --onefile` and produces a single
executable in `dist/`:

| OS      | Output                    |
|---------|---------------------------|
| Windows | `dist/ProductScraper.exe` |
| macOS   | `dist/ProductScraper.app` |
| Linux   | `dist/ProductScraper`     |

The executable bundles the Python runtime, tkinter, `requests`, and `beautifulsoup4`,
so end users need neither Python nor a virtual environment — just double-click it.

## Releases

A GitHub Actions workflow (`.github/workflows/release.yml`) builds the app on Linux
and Windows and publishes a GitHub Release with both executables attached. Trigger it
by pushing a version tag (e.g. `v1.1.0`) or via **Actions → Build & Release → Run
workflow**. Release `v1.0.1` ships `ProductScraper` (Linux) and `ProductScraper.exe`
(Windows).

## Usage

### Graphical interface (recommended)

```bash
python gui.py
```

This opens a window where you can:

- Type a **search word** (e.g. `graphics cards`) — this is the term queried on each marketplace.
- Tick the **marketplaces** to search (OLXbg, Bazarbg, Facebook, Carsbg, Mobilebg).
- For the two **car marketplaces** (Carsbg, Mobilebg) pick a **Vehicle brand** and **Model**
  from the dropdowns instead — their search UIs are brand/model filters, not free text.
  Leave them empty to search all brands/models. The keyword is ignored for these two.
  When either car market is ticked, **OLXbg and Bazarbg search with this brand/model**
  (e.g. `Audi A4`) as their keyword instead of the text in the Keyword box.
- (Optional) Enter **description keywords** (comma-separated, e.g. `gaming, rgb`). When provided,
  the scraper **opens each listing's ad page** and reads the full product description (from the
  page's JSON-LD / meta description), keeping only listings whose description contains **any** of
  the keywords (case-insensitive). Leave blank to keep all listings without extra detail-page requests.
- Click **Scrape** — results appear in the table while a live log shows progress.
- Click **Export CSV…** to save the current results to a file of your choice.
- Click **Clear** to reset.

### Command line

```bash
python scraper.py
```

Runs a demo scrape (keyword `graphics cards`, markets OLXbg + Bazarbg + Carsbg +
Mobilebg, vehicle Audi A4) and writes `listings_output.csv`. Because the car
marketplaces are included, OLXbg and Bazarbg search with the keyword `Audi A4`
(the vehicle brand/model) rather than `graphics cards`. You can also use it as a library:

```python
from scraper import ProductScraper

scraper = ProductScraper(
    keyword="graphics cards",                 # the search word
    search_markets={"OLXbg", "Bazarbg", "Facebook", "Carsbg", "Mobilebg"},
    description_keywords=["gaming", "rgb"],   # optional description filter (any-of)
    brand="Audi",                             # vehicle brand (Carsbg / Mobilebg)
    model="A4",                               # vehicle model (Carsbg / Mobilebg)
)
results = scraper.run()          # returns List[ProductListing], also exports CSV
```

### Individual scrapers

```python
from src.olxbg_scraper import OLXBGScraper

scraper = OLXBGScraper("laptop")
for listing in scraper.scrape("laptop"):
    print(listing.title, listing.price, listing.url)
```

The two car marketplaces search by brand/model, so they take `brand`/`model` instead of
a keyword. Both expose `fetch_brands()` / `fetch_models(brand)` so you can populate your
own selectors, and accept either a display name or the site's internal id/slug:

```python
from src.carsbg_scraper import CarsBGScraper      # cars.bg chip filters
from src.mobilebg_scraper import MobileBGScraper  # mobile.bg searchForms AUTO

cars = CarsBGScraper(brand="Audi", model="A4")
for listing in cars.scrape():
    print(listing.title, listing.price, listing.url)

mobile = MobileBGScraper(brand="BMW", model="X5")
print([name for _id, name in mobile.fetch_brands()])   # live brand list
```

## Data Model

All scrapers produce `ProductListing` objects (`src/models.py`):

| Field         | Type  | Default      | Description                         |
|---------------|-------|--------------|-------------------------------------|
| `title`       | str   | *(required)* | The product/listing title           |
| `url`         | str   | *(required)* | Link to the listing                 |
| `price`       | float | `0.0`        | Parsed numeric price (0.0 if unset) |
| `description` | str   | `""`         | Short description / location+date   |
| `source`      | str   | `"Unknown"`  | Originating marketplace             |

## Output Format

CSV columns (see `CSV_FIELDNAMES` in `scraper.py`):

```
title,description,price,url,source
```

## Testing

The unit tests use only the standard library:

```bash
python test_scraper.py
# or
python -m unittest test_scraper -v
```

They cover the data model, price parsing (both `.` and `,` decimal conventions plus
US-style comma thousands), the car-marketplace chip/filter parsing, the orchestrator's
market-selection/fallback behaviour, and CSV export.

## Notes & Limitations

- **cars.bg** has no free-text keyword search: its filter is the set of
  `mdc-chip-set mdc-chip-set--choice` chip groups on `carslist.php` (brand, model,
  fuel, gearbox, condition, ...). `CarsBGScraper` therefore searches by brand/model
  chip ids, walking every results page and de-duplicating by URL.
- **mobile.bg** likewise searches by its `searchForms AUTO` form (category `pubtype` +
  brand `marka` + `model`) rather than a keyword; `MobileBGScraper` expresses that
  selection as the site's SEF listing URLs (`/obiavi/avtomobili-dzhipove/<brand>/<model>`).
  Its pages are windows-1251 encoded, which the scraper handles.
- **Facebook Marketplace** scraping is a placeholder (`src/facebook_scraper.py`).
  Real scraping requires authentication and browser automation (e.g. Selenium);
  for now it returns no live listings and the orchestrator adds a labelled fallback
  entry so the market is still represented in the output.
- OLX.bg and Bazar.bg selectors are tuned to their current live markup and may need
  adjustment if those sites change their HTML.
- Result pagination is capped by the marketplaces themselves: OLX.bg exposes at most
  25 pages (1000 results) per search and Bazar.bg at most 25 pages. The scrapers read
  each site's page count from the page and stop early when a page adds nothing new.
- When description keywords are set, each scraper opens every listing's ad page to read the full
  product description (one extra request per listing, fetched concurrently). With pagination
  enabled this can mean hundreds or thousands of detail-page requests for broad keywords.
- The `data/` directory is currently unused and reserved for raw/intermediate data.