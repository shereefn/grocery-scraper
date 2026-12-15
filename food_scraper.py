import base64
import concurrent.futures
import html as html_lib
import json
import logging
import os
import re
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
os.makedirs("food", exist_ok=True)

OUTPUT_HTML = Path("food/index.html")
OUTPUT_JSON = Path("food/food_deals.json")

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/126.0.0.0 Safari/537.36"
)

# Priority Riyadh brands on Ninja KSA (international chains + famous Saudi brands).
# Tuple format: (Canonical Brand Name, Ninja KSA Restaurant URL)
NINJA_CURATED_BRANDS: List[Tuple[str, str]] = [
    # International brands
    ("KFC", "https://ananinja.com/sa/en/restaurants/r/kfc-2840"),
    ("McDonald's", "https://ananinja.com/sa/en/restaurants/mcdonald-s-saudi-8605"),
    ("Burger King", "https://ananinja.com/sa/en/restaurants/burger-king-1924"),
    ("Pizza Hut", "https://ananinja.com/sa/en/restaurants/pizza-hut-6152"),
    ("Domino's Pizza", "https://ananinja.com/sa/en/restaurants/dominos-23600"),
    ("Papa John's", "https://ananinja.com/sa/en/restaurants/papa-johns-8210"),
    ("Popeyes", "https://ananinja.com/sa/en/restaurants/popeyes-1338"),
    ("Hardee's", "https://ananinja.com/sa/en/restaurants/hardee-s-6036"),
    ("Subway", "https://ananinja.com/sa/en/restaurants/subway-33491"),
    ("Texas Chicken", "https://ananinja.com/sa/en/restaurants/texas-chicken-2058"),
    ("Krispy Kreme", "https://ananinja.com/sa/en/restaurants/krispy-kreme-doughnuts-6079"),
    ("Dunkin'", "https://ananinja.com/sa/en/restaurants/dunkin-22070"),
    # Famous Saudi brands
    ("AlBaik", "https://ananinja.com/sa/en/restaurants/r/albaik-8007"),
    ("Kudu", "https://ananinja.com/sa/en/restaurants/kudu-2167"),
    ("Al Tazaj", "https://ananinja.com/sa/en/restaurants/al-tazaj-8500"),
    ("Shawarmer", "https://ananinja.com/sa/en/restaurants/r/shawarmer-2872"),
    ("Maestro Pizza", "https://ananinja.com/sa/en/restaurants/maestro-pizza-32406"),
    ("Jan Burger", "https://ananinja.com/sa/en/restaurants/jan-burger-1767"),
    ("Shawarma Classic", "https://ananinja.com/sa/en/restaurants/shawarma-classic-3435"),
    ("Mama Noura", "https://ananinja.com/sa/en/restaurants/mama-noura-1674"),
    ("AlRomansiah", "https://ananinja.com/sa/en/restaurants/r/alromansiah-2100"),
    ("Hashi Basha", "https://ananinja.com/sa/en/restaurants/hashi-basha-3674"),
]

# Listing & top cuisine pages on Ninja KSA to auto-discover additional Riyadh deals
NINJA_DISCOVERY_PAGES: List[str] = [
    "https://ananinja.com/sa/en/restaurants",
    "https://ananinja.com/sa/en/restaurants/cuisines/fast-food-6",
    "https://ananinja.com/sa/en/restaurants/cuisines/burger-12",
    "https://ananinja.com/sa/en/restaurants/cuisines/fried-chicken-321",
    "https://ananinja.com/sa/en/restaurants/cuisines/pizza-120",
    "https://ananinja.com/sa/en/restaurants/cuisines/shawarma-13",
    "https://ananinja.com/sa/en/restaurants/cuisines/saudi-86",
]

MAX_DISCOVERED_RESTAURANTS = 25
MAX_DEALS_PER_STORE = 25
NON_FOOD_KEYWORDS = ("flowers", "butchery", "pharmacy", "grocery", "supermarket", "pet")

OOTLAH_RIYADH_URL = (
    "https://www.ootlah.com/en/sa-restaurants-offers-riyadh-province-riyadh.html"
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# HTTP Helper
# ---------------------------------------------------------------------------
def fetch_url(url: str, timeout: int = 20) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="ignore")


def strip_tags(text: str) -> str:
    cleaned = re.sub(r"<[^>]+>", " ", text)
    cleaned = html_lib.unescape(cleaned).replace("\xa0", " ")
    return re.sub(r"\s+", " ", cleaned).strip()


def parse_price(text: str) -> Optional[float]:
    cleaned = strip_tags(text).replace(",", "")
    match = re.search(r"(\d+(?:\.\d+)?)", cleaned)
    if not match:
        return None
    try:
        return round(float(match.group(1)), 2)
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# Source 1: Ninja KSA (International & Saudi Fast-Food Deals)
# ---------------------------------------------------------------------------
def _slug_base(path: str) -> str:
    """Normalize '/sa/en/restaurants/r/kfc-2840' -> 'kfc' for branch deduplication."""
    slug = path.rstrip("/").split("/")[-1].lower()
    return re.sub(r"-\d+$", "", slug)


def _clean_ninja_store_name(raw_name: str) -> str:
    name = strip_tags(raw_name)
    # Remove trailing promo taglines like "KFC - Doom Menu is out now"
    if " - " in name:
        name = name.split(" - ", 1)[0].strip()
    name = re.sub(r"\s*🔥.*$", "", name).strip()
    return name or "Ninja Restaurant"


def discover_ninja_restaurants(existing_bases: set) -> List[Tuple[Optional[str], str]]:
    """Discover additional Riyadh restaurants with active discount badges on Ninja KSA."""
    discovered: List[Tuple[Optional[str], str]] = []
    seen_bases = set(existing_bases)

    def _fetch_listing(page_url: str) -> str:
        try:
            return fetch_url(page_url, timeout=15)
        except Exception as exc:
            log.warning("Ninja discovery failed for %s: %s", page_url, exc)
            return ""

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        pages = list(pool.map(_fetch_listing, NINJA_DISCOVERY_PAGES))

    card_pattern = re.compile(
        r'<a[^>]*href="(/sa/en/restaurants/(?!cuisines/)[^"/]+)"[^>]*>(.*?)</a>',
        re.S,
    )

    for html_doc in pages:
        if not html_doc:
            continue
        for href, inner in card_pattern.findall(html_doc):
            if len(discovered) >= MAX_DISCOVERED_RESTAURANTS:
                break
            # Skip non-food shops listed in Ninja's directory (e.g. flower shops, butchers)
            card_text_lower = strip_tags(inner).lower()
            if any(re.search(rf"\b{kw}\b", card_text_lower) for kw in NON_FOOD_KEYWORDS):
                continue
            # Only follow restaurants advertising active discounts/offers
            if not re.search(r"(?:%\s*Off|Discount|1\s*SAR|Buy\s*One|BOGO)", inner, re.I):
                continue
            base = _slug_base(href)
            if not base or base in seen_bases:
                continue
            # Extract store title from card's <h4> if available
            h4_match = re.search(r"<h4[^>]*>(.*?)</h4>", inner, re.S)
            store_name = _clean_ninja_store_name(h4_match.group(1)) if h4_match else None
            seen_bases.add(base)
            discovered.append((store_name, f"https://ananinja.com{href}"))

    log.info("🔍 Discovered %d additional Riyadh restaurants with offers on Ninja KSA", len(discovered))
    return discovered


def parse_ninja_restaurant_page(
    html_doc: str,
    page_url: str,
    canonical_store: Optional[str],
    today_str: str,
) -> List[Dict]:
    """Extract discounted menu deals (items with both discounted and original price)."""
    store_name = canonical_store
    if not store_name:
        h1_match = re.search(r"<h1[^>]*>(.*?)</h1>", html_doc, re.S)
        store_name = _clean_ninja_store_name(h1_match.group(1)) if h1_match else "Ninja Restaurant"

    results: List[Dict] = []
    seen_items = set()

    # Each menu item card is an <a> pointing to /sa/en/restaurants/.../<item-slug>
    anchor_pattern = re.compile(
        r'<a[^>]*href="(/sa/en/restaurants/[^"]+)"[^>]*>(.*?)</a>',
        re.S,
    )

    for href, inner in anchor_pattern.findall(html_doc):
        # Must contain a discounted price pair (red strong price + line-through old price)
        price_pair = re.search(
            r'text-red-500[^>]*>(.*?)</strong>\s*<p[^>]*line-through[^>]*>(.*?)</p>',
            inner,
            re.S,
        )
        if not price_pair:
            continue

        new_price = parse_price(price_pair.group(1))
        old_price = parse_price(price_pair.group(2))
        if not new_price or not old_price or new_price <= 0 or old_price <= new_price:
            continue

        h4_match = re.search(r"<h4[^>]*>(.*?)</h4>", inner, re.S)
        if not h4_match:
            continue
        title = strip_tags(h4_match.group(1))
        if not title:
            continue

        item_key = title.lower()
        if item_key in seen_items:
            continue
        seen_items.add(item_key)

        img_match = re.search(r'<img[^>]*src="([^"]+)"', inner, re.S)
        image_url = html_lib.unescape(img_match.group(1)) if img_match else ""
        if image_url.startswith("//"):
            image_url = "https:" + image_url
        elif image_url.startswith("/"):
            image_url = "https://ananinja.com" + image_url
        # Request a crisp card thumbnail width
        image_url = re.sub(r"w=\d+", "w=512", image_url)

        discount_pct = round((1.0 - (new_price / old_price)) * 100)
        if discount_pct <= 0:
            continue

        deal_url = f"https://ananinja.com{href}" if href.startswith("/") else page_url

        results.append(
            {
                "Store": store_name,
                "Product": title,
                "Price": new_price,
                "Old_Price": old_price,
                "Offer": f"{discount_pct}% Off",
                "Image_URL": image_url,
                "Deal_URL": deal_url,
                "Source": "Ninja",
                "Fetched_Date": today_str,
            }
        )

    results.sort(
        key=lambda d: float(re.search(r"[\d.]+", d.get("Offer", "0")).group(0)),
        reverse=True,
    )
    return results[:MAX_DEALS_PER_STORE]


def scrape_ninja_ksa(today_str: str) -> List[Dict]:
    log.info("🍔 Scraping Riyadh restaurant offers from Ninja KSA...")
    curated_bases = {_slug_base(url) for _, url in NINJA_CURATED_BRANDS}
    targets: List[Tuple[Optional[str], str]] = list(NINJA_CURATED_BRANDS)
    targets.extend(discover_ninja_restaurants(curated_bases))

    all_deals: List[Dict] = []

    def _scrape_one(target: Tuple[Optional[str], str]) -> List[Dict]:
        brand, url = target
        try:
            doc = fetch_url(url, timeout=20)
            deals = parse_ninja_restaurant_page(doc, url, brand, today_str)
            if deals:
                log.info("  ✓ %-20s → %d deals", brand or url.split("/")[-1], len(deals))
            return deals
        except Exception as exc:
            log.warning("  ✗ Failed to scrape %s (%s): %s", brand or url, url, exc)
            return []

    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
        for batch in pool.map(_scrape_one, targets):
            all_deals.extend(batch)

    log.info("🏁 Ninja KSA total discounted deals extracted: %d", len(all_deals))
    return all_deals


# ---------------------------------------------------------------------------
# Source 2: Ootlah Riyadh (Dining & Hotel Buffet Vouchers)
# ---------------------------------------------------------------------------
def _extract_ootlah_store(agency_name: str, offer_title: str) -> str:
    store = (agency_name or "").strip()
    # Ootlah groups several mall food-court brands under "Al Othaim Food"
    if not store or store.lower() == "al othaim food":
        cleaned = re.split(
            r"\s+(?:Offers?|Offer|Riyadh|El\s+Riyadh|Al\s+Riyadh)\b",
            offer_title,
            maxsplit=1,
            flags=re.I,
        )[0].strip(" :-–—")
        if cleaned and len(cleaned) <= 40:
            return cleaned
    return store or "Ootlah Dining"


def scrape_ootlah_riyadh(today_str: str) -> List[Dict]:
    log.info("🍽️ Scraping Riyadh dining & buffet vouchers from Ootlah...")
    try:
        body = fetch_url(OOTLAH_RIYADH_URL, timeout=20)
    except Exception as exc:
        log.warning("❌ Failed to fetch Ootlah Riyadh: %s", exc)
        return []

    # Reconstruct Next.js RSC stream chunks and decode the offers JSON array
    chunks = re.findall(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)', body, re.S)
    parts: List[str] = []
    for chunk in chunks:
        try:
            parts.append(json.loads('"' + chunk + '"'))
        except Exception:
            continue
    joined = "".join(parts)

    decoder = json.JSONDecoder()
    offers_raw: List[Dict] = []
    for match in re.finditer(r'\[\{"id":\d+,"name":', joined):
        try:
            arr, _ = decoder.raw_decode(joined, match.start())
            if isinstance(arr, list) and arr and isinstance(arr[0], dict) and "price_sar" in arr[0]:
                offers_raw = arr
                break
        except Exception:
            continue

    results: List[Dict] = []
    for item in offers_raw:
        if item.get("booking_active") != 1:
            continue
        title = (item.get("name") or "").strip()
        slug = (item.get("slug") or "").strip()
        offer_id = item.get("id")
        if not title or not slug or not offer_id:
            continue

        price_sar_obj = item.get("price_sar") or {}
        price_val = price_sar_obj.get("price")
        try:
            price = round(float(price_val), 2)
        except (TypeError, ValueError):
            continue
        if price <= 0:
            continue

        discount_val = item.get("discount") or 0
        try:
            discount = float(discount_val)
        except (TypeError, ValueError):
            discount = 0.0

        # Compute original SAR price cleanly from Ootlah's USD ratio or discount %
        old_price: Optional[float] = None
        usd_old = item.get("price")
        usd_new = item.get("new_price")
        try:
            if usd_old and usd_new and float(usd_old) > float(usd_new) > 0:
                old_price = round(price * (float(usd_old) / float(usd_new)), 2)
            elif 0 < discount < 99:
                old_price = round(price / (1.0 - (discount / 100.0)), 2)
        except (TypeError, ValueError, ZeroDivisionError):
            old_price = None

        offer_str = f"{round(discount)}% Off" if discount >= 1 else ""

        agency = item.get("agency") or {}
        store_name = _extract_ootlah_store(agency.get("name", ""), title)

        card_cover = item.get("card_cover") or {}
        poster = (card_cover.get("poster") or "").strip()
        if not poster:
            gallery = item.get("gallery") or []
            poster = gallery[0] if gallery else ""

        if poster.startswith("http"):
            image_url = poster
        elif poster:
            encoded_path = urllib.parse.quote(poster.lstrip("/"), safe="")
            image_url = f"https://www.ootlah.com/api/proxy-image?path={encoded_path}&w=560&q=70&f=webp"
        else:
            image_url = ""

        deal_url = f"https://www.ootlah.com/en/attractions-sarpruh-oth{offer_id}-{slug}.html"

        results.append(
            {
                "Store": store_name,
                "Product": title,
                "Price": price,
                "Old_Price": old_price,
                "Offer": offer_str,
                "Image_URL": image_url,
                "Deal_URL": deal_url,
                "Source": "Ootlah",
                "Fetched_Date": today_str,
            }
        )

    log.info("🏁 Ootlah Riyadh total active deals extracted: %d", len(results))
    return results


# ---------------------------------------------------------------------------
# HTML Generator (GoDeals /food/ page)
# ---------------------------------------------------------------------------
def _svg_data_uri(svg_path: Path, fallback_url: str) -> str:
    if svg_path.exists():
        encoded = base64.b64encode(svg_path.read_bytes()).decode("ascii")
        return f"data:image/svg+xml;base64,{encoded}"
    return fallback_url


def save_html(data: List[Dict]) -> None:
    # Escape </script> defensively so embedded JSON can never break out of <script>
    products_json = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    ninja_badge_src = _svg_data_uri(Path("sources/ninja.svg"), "/sources/ninja.svg")
    ootlah_badge_src = _svg_data_uri(Path("sources/ootlah.svg"), "/sources/ootlah.svg")
    d4d_badge_src = _svg_data_uri(Path("sources/d4d.svg"), "/sources/d4d.svg")

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>GoDeals | Food Offers</title>
<!-- CLEANED: Linking to central stylesheet -->
<link rel="stylesheet" href="/style.css?v=3">
<!-- GOOGLE ADSENSE SCRIPT -->
<script async src="https://pagead2.googlesyndication.com/pagead/js/adsbygoogle.js?client=ca-pub-6223148495032323" crossorigin="anonymous"></script>
<!-- CLEANED: Linking to central navbar injection script -->
<script src="/nav.js?v=2" defer></script>
</head>
<body>

<div class="sidebar-overlay" id="sidebarOverlay" onclick="toggleSidebar()"></div>

<div class="sidebar" id="filterSidebar">
  <div class="sidebar-header">
    <h2>Filters & Sorting</h2>
    <button class="close-btn" onclick="toggleSidebar()">&times;</button>
  </div>
  
  <div class="sidebar-content">
    
<div class="filter-group">
    <label>SORT BY</label>
    <select id="sortDropdown" onchange="applyFilters()">
        <option value="offer-desc" selected>Highest Offer % + Newest</option>
        <option value="store-asc">Store/Restaurant (A to Z)</option>
        <option value="price-asc">Price: Low to High</option>
        <option value="price-desc">Price: High to Low</option>
    </select>
</div>

    <div class="filter-group">
      <label>Max Price</label>
      <div class="slider-container">
        <input type="range" id="filter-price" min="0" max="10000" value="10000" step="5" oninput="applyFilters()">
        <span id="price-range-label"><span style="font-family: Arial, sans-serif;">﷼</span> 10,000</span>
      </div>
    </div>
    
<div class="filter-group">
                <label>FILTER BRANDS / RESTAURANTS</label>
                <input type="text" id="storeSearchInput" class="store-search-box" placeholder="Find a restaurant..." onkeyup="filterStoreList()">
                
                <div class="checkbox-panel" id="store-checkboxes">
                    </div>
            </div>
            
    <button class="filter-btn" style="padding: 12px; background: #1a73e8; color: #fff; border: none; border-radius: 8px; font-weight: 600; cursor: pointer; width: 100%;" onclick="toggleSidebar()">Apply Filters</button>
    <button class="btn-reset" onclick="resetFilters()">Clear All Filters</button>
  </div>
</div>

<div class="main-wrapper">
  <div class="meta-bar">
    <span id="count">Loading deals...</span>
  </div>

  <div id="deal-grid" class="deal-grid">
  </div>
  <div id="sentinel" class="loading-indicator">Scroll down for more deals...</div>
</div>

<div id="popup-overlay" onclick="closePopup(event)">
  <div id="popup-box">
    <button id="popup-close" onclick="closePopup(event)">&#10005;</button>
    <img id="popup-img" src="" alt="" onclick="toggleZoom(event)">
    <div id="popup-title"></div>
  </div>
</div>

<script>
  const rawData = {products_json}; 
  
  // --- 1. GLOBAL DATA CLEANUP & DEDUPLICATION ---
  let uniqueDealsMap = new Map();
  rawData.forEach(item => {{
      const store = (item.Store || item.Restaurant || "").trim().toLowerCase();
      const title = (item.Product || item.Deal_Name || item.Deal_Title || "Unknown item").trim().toLowerCase();
      const dedupeKey = `${{store}}|${{title}}`;
      if (!uniqueDealsMap.has(dedupeKey)) {{
          uniqueDealsMap.set(dedupeKey, item);
      }}
  }});
  const uniqueDeals = Array.from(uniqueDealsMap.values());
  // ----------------------------------------------

  let filteredData = [];
  let currentIndex = 0;
  const CHUNK_SIZE = 20;

  const dealGrid = document.getElementById('deal-grid');
  const sentinel = document.getElementById('sentinel');
  const countLabel = document.getElementById('count');

  function escapeHtml(str) {{
      return String(str || "")
          .replace(/&/g, "&amp;")
          .replace(/</g, "&lt;")
          .replace(/>/g, "&gt;")
          .replace(/"/g, "&quot;")
          .replace(/'/g, "&#39;");
  }}

  function formatDisplayDate(dateStr) {{
      if (!dateStr) return "";
      const parts = dateStr.split('-');
      if (parts.length !== 3) return dateStr;
      const months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
      const day = parts[2].padStart(2, '0');
      return `${{day}}/${{months[parseInt(parts[1], 10) - 1]}}/${{parts[0]}}`;
  }}

  function formatPriceNumber(num) {{
      if (num == null) return "";
      return Number(num).toLocaleString('en-US', {{ minimumFractionDigits: 0, maximumFractionDigits: 2 }});
  }}

  const rawStoreList = [];
  uniqueDeals.forEach(r => {{
      const storeName = r.Store || r.Restaurant;
      if (storeName) {{
          rawStoreList.push(storeName.trim());
      }}
  }});
  const stores = [...new Set(rawStoreList)].sort();
  
  const cbContainer = document.getElementById('store-checkboxes');
  stores.forEach(s => {{
    if(!s) return;
    const lbl = document.createElement('label');
    lbl.className = 'checkbox-label';
    const cb = document.createElement('input');
    cb.type = 'checkbox';
    cb.value = s;
    cb.className = 'store-cb';
    cb.addEventListener('change', () => window.applyFilters());
    lbl.appendChild(cb);
    lbl.appendChild(document.createTextNode(' ' + s));
    cbContainer.appendChild(lbl);
  }});

  const prices = uniqueDeals.map(r => r.Price).filter(p => p > 0);
  const maxPrice = prices.length ? Math.ceil(Math.max(...prices) / 10) * 10 : 100;
  const slider = document.getElementById('filter-price');
  slider.max   = maxPrice;
  slider.value = maxPrice;
  document.getElementById('price-range-label').innerHTML = '<span style="font-family: Arial, sans-serif;">﷼</span> ' + formatPriceNumber(maxPrice);

  const sidebar = document.getElementById('filterSidebar');
  const overlay = document.getElementById('sidebarOverlay');
  
  window.toggleSidebar = function() {{
    sidebar.classList.toggle('open');
    overlay.classList.toggle('active');
  }};
  
  function getOfferVal(offerStr) {{
      if (!offerStr) return 0;
      const match = String(offerStr).match(/[\\d.]+/);
      return match ? parseFloat(match[0]) : 0;
  }}

  function applyFilters() {{
    const searchInput = document.getElementById('filter-product');
    const searchQuery = searchInput ? searchInput.value.toLowerCase().trim() : "";
    const searchTokens = searchQuery.split(/\\s+/).filter(token => token.length > 0);
    
    const sortVal     = document.getElementById('sortDropdown').value;
    const max         = parseFloat(slider.value);
    
    const checkedBoxes = Array.from(document.querySelectorAll('.store-cb:checked'));
    const selectedStores = checkedBoxes.map(cb => cb.value);

    document.getElementById('price-range-label').innerHTML = '<span style="font-family: Arial, sans-serif;">﷼</span> ' + formatPriceNumber(max);

    filteredData = uniqueDeals.filter(item => {{
      const pName = item.Deal_Name || item.Product || item.Deal_Title || "Unknown item";
      const sName = item.Restaurant || item.Store || "";
      const searchableText = `${{pName}} ${{sName}}`.toLowerCase();
      
      let matchSearch = true;
      if (searchTokens.length > 0) {{
          matchSearch = searchTokens.every(token => searchableText.includes(token));
      }}

      const matchStore  = selectedStores.length === 0 || selectedStores.includes(sName.trim());
      const matchPrice  = (item.Price == null) || (item.Price <= max);
      
      return matchSearch && matchStore && matchPrice;
    }});

    if (sortVal === 'price-asc') {{
        filteredData.sort((a, b) => (a.Price || 0) - (b.Price || 0));
    }} else if (sortVal === 'price-desc') {{
        filteredData.sort((a, b) => (b.Price || 0) - (a.Price || 0));
    }} else if (sortVal === 'store-asc') {{
        filteredData.sort((a, b) => (a.Restaurant || a.Store || "").localeCompare(b.Restaurant || b.Store || ""));
    }} else if (sortVal === 'offer-desc') {{
        filteredData.sort((a, b) => {{
            const offerDiff = getOfferVal(b.Offer) - getOfferVal(a.Offer);
            if (offerDiff !== 0) return offerDiff;
            
            const dateA = a.Fetched_Date || "";
            const dateB = b.Fetched_Date || "";
            return dateB.localeCompare(dateA);
        }});
    }}

    currentIndex = 0;
    if (dealGrid) dealGrid.innerHTML = ''; 

    if (filteredData.length === 0) {{
        if (sentinel) sentinel.style.display = 'none';
        if (countLabel) countLabel.innerHTML = `Showing <strong>0</strong> of <strong>0</strong> deals`;
        if (dealGrid) {{
            const hasAnyDeals = uniqueDeals.length > 0;
            dealGrid.innerHTML = hasAnyDeals
                ? `<div class="empty-state">
                     <h3>No matching food deals found</h3>
                     <p>Try adjusting your search or clearing your active filters.</p>
                     <button class="empty-state-btn" onclick="resetFilters()">Clear All Filters</button>
                   </div>`
                : `<div class="empty-state">
                     <h3>No food deals available right now</h3>
                     <p>Food offers are currently unavailable. Check back later or browse grocery deals in the meantime.</p>
                     <a href="/" class="empty-state-btn">Browse Grocery Deals</a>
                   </div>`;
        }}
        return;
    }}
    
    loadMore();
  }}
  window.applyFilters = applyFilters;

  const sourceBadgeMap = {{
      "ninja": {{ src: "{ninja_badge_src}", alt: "Ninja KSA", width: 72, height: 22 }},
      "ootlah": {{ src: "{ootlah_badge_src}", alt: "Ootlah", width: 78, height: 22 }},
      "d4d": {{ src: "{d4d_badge_src}", alt: "D4D Online", width: 64, height: 22 }}
  }};

  function loadMore() {{
    if (!dealGrid || !sentinel) return;
    
    if (currentIndex >= filteredData.length) {{
        sentinel.style.display = 'none';
        if (filteredData.length === 0 && countLabel) {{
            countLabel.innerHTML = `Showing <strong>0</strong> of <strong>0</strong> deals`;
        }}
        return;
    }}
    sentinel.style.display = 'block';

    const chunk = filteredData.slice(currentIndex, currentIndex + CHUNK_SIZE);
    const fragment = document.createDocumentFragment();

    const riyalSymbol = `<span style="font-family: Arial, sans-serif;" aria-label="SAR" title="SAR">﷼</span>`;

    chunk.forEach(item => {{
      const card = document.createElement('div');
      card.className = 'card';
      
      const pName = item.Deal_Name || item.Product || item.Deal_Title || "Unknown item";
      const sName = item.Restaurant || item.Store || "Unknown place";
      
      const dealUrl = item.Deal_URL || item.URL || item.Link || "#";
      const safeName = escapeHtml(pName);
      const safeStore = escapeHtml(sName);
      const safeUrl = escapeHtml(dealUrl);
      const safeImg = escapeHtml(item.Image_URL || "");
      
      const imgWrapper = document.createElement('div');
      imgWrapper.className = 'card-img-wrapper';
      if (item.Image_URL) {{
          const imgEl = document.createElement('img');
          imgEl.src = item.Image_URL;
          imgEl.alt = pName;
          imgEl.loading = 'lazy';
          imgEl.onclick = () => openPopup(item.Image_URL, pName);
          imgWrapper.appendChild(imgEl);
      }} else {{
          imgWrapper.textContent = "No image";
      }}

      const priceHtml = item.Price != null
          ? `<div class="price-badge">${{riyalSymbol}} <span class="card-price">${{formatPriceNumber(item.Price)}}</span></div>` 
          : "";
          
      const oldPriceHtml = item.Old_Price ? `<span class="card-old-price">${{riyalSymbol}} ${{formatPriceNumber(item.Old_Price)}}</span>` : "";
      const offerStr = item.Offer ? `<span class="badge-offer">${{escapeHtml(item.Offer)}}</span>` : "";

      const displayDate = formatDisplayDate(item.Fetched_Date);
      const fetchDate = item.Fetched_Date ? `Updated: ${{displayDate}}` : "";
      const sourceName = item.Source || (dealUrl.includes("ootlah.com") ? "Ootlah" : (dealUrl.includes("ananinja.com") ? "Ninja" : "Source"));
      const safeSource = escapeHtml(sourceName);
      const badgeInfo = sourceBadgeMap[sourceName.toLowerCase()];
      const sourceLinkHtml = badgeInfo
          ? `<img src="${{badgeInfo.src}}" alt="${{badgeInfo.alt}}" class="source-badge" width="${{badgeInfo.width}}" height="${{badgeInfo.height}}">`
          : `${{safeSource}} ↗`;

      card.appendChild(imgWrapper);
      card.insertAdjacentHTML('beforeend', `
          <a href="${{safeUrl}}" target="_blank" rel="noopener noreferrer nofollow" class="title-link" title="View Deal on ${{safeSource}}">
              <div class="card-title">${{safeName}}</div>
          </a>
          <div class="card-price-row">
              ${{priceHtml}}
              ${{oldPriceHtml}}
              ${{offerStr}}
          </div>
          <div class="card-store">${{safeStore}}</div>
          <div class="card-footer-row">
              <span class="card-date">${{fetchDate}}</span>
              <a href="${{safeUrl}}" target="_blank" rel="noopener noreferrer nofollow" class="card-source-link" title="View on ${{safeSource}}" aria-label="View on ${{safeSource}}">${{sourceLinkHtml}}</a>
          </div>
      `);
      fragment.appendChild(card);
    }});

    dealGrid.appendChild(fragment);
    currentIndex += chunk.length;
    
    countLabel.innerHTML = `Showing <strong>${{currentIndex}}</strong> of <strong>${{filteredData.length}}</strong> deals`;
  }}

  setTimeout(() => {{
      const observer = new IntersectionObserver((entries) => {{
        if (entries[0].isIntersecting) {{
            loadMore();
        }}
      }}, {{ rootMargin: "200px" }}); 
      
      applyFilters();
      if (sentinel) observer.observe(sentinel);
  }}, 100);

  window.resetFilters = function() {{
    const searchInput = document.getElementById('filter-product');
    if (searchInput) searchInput.value = '';
    
    document.getElementById('sortDropdown').value = 'offer-desc'; 
    document.getElementById('storeSearchInput').value = '';
    document.querySelectorAll('.store-cb').forEach(cb => cb.checked = false);
    slider.value = maxPrice;
    filterStoreList();
    applyFilters();
  }};

  window.filterStoreList = function() {{
      let input = document.getElementById('storeSearchInput').value.toLowerCase();
      let storeLabels = document.querySelectorAll('.checkbox-label');
      
      storeLabels.forEach(label => {{
          let storeName = label.innerText.toLowerCase();
          if (storeName.includes(input)) {{
              label.style.display = "flex";
          }} else {{
              label.style.display = "none";
          }}
      }});
  }};

  window.openPopup = function(src, title) {{
    const img = document.getElementById('popup-img');
    img.src = src;
    img.classList.remove('zoomed'); 
    
    document.getElementById('popup-title').textContent = title;
    
    document.getElementById('popup-overlay').classList.add('active');
  }};

  window.toggleZoom = function(e) {{
    e.stopPropagation(); 
    const img = document.getElementById('popup-img');
    img.classList.toggle('zoomed');
  }};

  window.closePopup = function(e) {{
    if (e && e.target && e.target.id === 'popup-img') return;
    
    if (!e || e.target === document.getElementById('popup-overlay') || e.currentTarget === document.getElementById('popup-close')) {{
      document.getElementById('popup-overlay').classList.remove('active');
    }}
  }};

  document.addEventListener('keydown', e => {{
    if (e.key === 'Escape') {{
      document.getElementById('popup-overlay').classList.remove('active');
    }}
  }});
  
</script>
</body>
</html>"""

    OUTPUT_HTML.write_text(html, encoding="utf-8")
    log.info("Saved HTML → %s", OUTPUT_HTML)


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------
def main() -> None:
    today_str = datetime.now().strftime("%Y-%m-%d")

    ninja_deals = scrape_ninja_ksa(today_str)
    ootlah_deals = scrape_ootlah_riyadh(today_str)
    new_results = ninja_deals + ootlah_deals
    log.info(
        "🏁 Combined food deals extracted: %d (Ninja: %d, Ootlah: %d)",
        len(new_results),
        len(ninja_deals),
        len(ootlah_deals),
    )

    raw_history: List[Dict] = []
    historical_data: List[Dict] = []
    if OUTPUT_JSON.exists():
        try:
            loaded = json.loads(OUTPUT_JSON.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                raw_history = loaded
                today_date = datetime.now()
                for item in raw_history:
                    date_str = item.get("Fetched_Date", "2000-01-01")
                    try:
                        item_date = datetime.strptime(date_str, "%Y-%m-%d")
                        if (today_date - item_date).days <= 7:
                            historical_data.append(item)
                    except ValueError:
                        pass
        except Exception:
            pass

    if not new_results and raw_history:
        log.warning(
            "⚠️ Scrape returned 0 deals — preserving %d existing deals instead of overwriting.",
            len(raw_history),
        )
        if not OUTPUT_HTML.exists():
            save_html(raw_history)
        return

    merged_dict: Dict[str, Dict] = {}
    for item in historical_data:
        key = f"{item.get('Product', '').strip().lower()}|{item.get('Store', '').strip().lower()}"
        merged_dict[key] = item

    for item in new_results:
        key = f"{item.get('Product', '').strip().lower()}|{item.get('Store', '').strip().lower()}"
        merged_dict[key] = item

    results = list(merged_dict.values())

    if results:
        OUTPUT_JSON.write_text(
            json.dumps(results, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        save_html(results)
        log.info("🎉 Done. %d total food deals saved to %s", len(results), OUTPUT_JSON)
    else:
        log.warning("🚨 ZERO DEALS SAVED!")
        OUTPUT_JSON.write_text("[]", encoding="utf-8")
        save_html([])


if __name__ == "__main__":
    main()
