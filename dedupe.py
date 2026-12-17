import concurrent.futures
import difflib
import io
import logging
import re
import urllib.request
from typing import Dict, Iterable, List, Optional, Set, Tuple

try:
    from PIL import Image
except ImportError:
    Image = None

log = logging.getLogger(__name__)

TWO_WORD_BRAND_PREFIXES: Set[str] = {
    "al", "abu", "signature", "herbal", "ritter", "dairy", "head", "clear",
    "pro", "dr", "mr", "st", "la", "le", "de", "el", "bin", "grand",
    "hyper", "royal", "golden", "green", "red", "blue", "black", "white",
}

GENERIC_NOUNS: Set[str] = {
    "soap", "shampoo", "conditioner", "toothpaste", "mouthwash", "dishwash",
    "detergent", "oil", "rice", "tea", "coffee", "milk", "juice", "water",
    "chips", "chocolate", "biscuit", "wafer", "cake", "cookie", "bread",
    "cheese", "butter", "cream", "yogurt", "chicken", "beef", "fish", "tuna",
    "shrimp", "fries", "potato", "tomato", "onion", "paste", "sauce",
    "ketchup", "honey", "sugar", "salt", "flour", "pasta", "noodle",
    "tissue", "diaper", "wipes", "lotion", "wash", "gel", "spray", "powder",
    "liquid", "pack", "box", "bag", "bottle", "tv", "chair", "table", "pot",
    "pan", "olive", "olives", "beans", "nuts", "dates", "icecream", "gum",
    "candy", "razor", "toothbrush", "cleaner",
}

FILLER_WORDS: Set[str] = {
    "and", "or", "the", "with", "of", "in", "for", "per", "asstd",
    "assorted", "astd", "asst", "items", "item", "pack", "packs", "value",
    "super", "free", "new", "selected", "flavours", "flavors", "mixed",
    "mix", "pc", "pcs", "count", "counts", "sheets", "ply",
}

DISTINCT_BRAND_PAIRS: Set[frozenset] = {
    frozenset(("saudia", "sadia")),
}

TOKEN_RE = re.compile(r"\d+(?:\.\d+)?(?:x\d+(?:\.\d+)?)?[a-z]*|[a-z][a-z0-9]*")
SIZE_RE = re.compile(
    r"^\d+(?:\.\d+)?(?:x\d+(?:\.\d+)?)?(?:g|kg|ml|l|pc|oz|in|mm|cm)$|^\d+x\d+$"
)


def split_stores(store_str: str) -> List[str]:
    """Split a combined store string safely while keeping 'Mark & Save' intact."""
    if not store_str:
        return []
    protected = re.sub(
        r"mark\s*&\s*save", "MARK__SAVE", str(store_str), flags=re.IGNORECASE
    )
    parts = [p.strip() for p in protected.split("&") if p.strip()]
    stores: List[str] = []
    has_mark_save = False
    for part in parts:
        upper = part.upper()
        if upper in ("MARK__SAVE", "MARK", "SAVE"):
            has_mark_save = True
        else:
            stores.append(part)
    if has_mark_save:
        stores.append("Mark & Save")

    deduped: Dict[str, str] = {}
    for store in stores:
        key = store.lower()
        if key not in deduped:
            deduped[key] = "Mark & Save" if key == "mark & save" else store
    return sorted(deduped.values(), key=lambda s: s.lower())


def format_stores(stores: Iterable[str]) -> str:
    """Deduplicate and join store names canonically using ' & '."""
    deduped: Dict[str, str] = {}
    for store in stores:
        cleaned = str(store or "").strip()
        if not cleaned:
            continue
        for single in split_stores(cleaned):
            key = single.lower()
            if key not in deduped:
                deduped[key] = "Mark & Save" if key == "mark & save" else single
    return " & ".join(sorted(deduped.values(), key=lambda s: s.lower()))


def parse_offer_pct(offer_str) -> float:
    """Extract numeric percentage from offer labels like '49.9 % Off'."""
    match = re.search(r"[\d.]+", str(offer_str or ""))
    return float(match.group(0)) if match else 0.0


def normalize_product_text(name: str) -> str:
    """Normalize compound words, accents, and measurement units in product titles."""
    s = str(name or "").lower()
    s = (
        s.replace("é", "e")
        .replace("è", "e")
        .replace("ä", "a")
        .replace("ö", "o")
        .replace("ü", "u")
        .replace("’", "'")
    )
    # Compound words and common brand prefixes
    s = re.sub(r"\btooth\s+paste\b", "toothpaste", s)
    s = re.sub(r"\btooth\s+brush\b", "toothbrush", s)
    s = re.sub(r"\bdish\s*wash(?:ing)?(?:\s+liquid)?\b", "dishwash", s)
    s = re.sub(r"\bdish\s+soap\b", "dishwash", s)
    s = re.sub(r"\bmouth\s+wash\b", "mouthwash", s)
    s = re.sub(r"\bice\s+cream\b", "icecream", s)
    s = re.sub(r"\bhand\s+wash\b", "handwash", s)
    s = re.sub(r"\bbody\s+wash\b", "bodywash", s)
    s = re.sub(r"\bface\s+wash\b", "facewash", s)
    s = re.sub(r"\bshower\s+gel\b", "showergel", s)
    s = re.sub(
        r"\bal\s+(safi|marai|batal|rabie|shifa|jameel|taie|wazir|jouf|kabeer|madina|wafa|hussain|raky|oumara|suman|walimah)\b",
        r"al\1",
        s,
    )

    # Units & multipliers
    s = re.sub(r"(\d+)'s\b", r"\1pc", s)
    s = re.sub(r"(\d+(?:\.\d+)?)\s*[*x×]\s*(\d+(?:\.\d+)?)", r"\1x\2", s)
    s = re.sub(r"(\d+(?:\.\d+)?)\s*(?:gms?|grams?|gr)\b", r"\1g", s)
    s = re.sub(r"(\d+(?:\.\d+)?)\s*(?:kgs?|kilos?|kilograms?)\b", r"\1kg", s)
    s = re.sub(r"(\d+(?:\.\d+)?)\s*(?:ltrs?|liters?|litres?|lt)\b", r"\1l", s)
    s = re.sub(r"(\d+(?:\.\d+)?)\s*(?:mls?)\b", r"\1ml", s)
    s = re.sub(
        r'(\d+(?:\.\d+)?)\s*(?:inches|inch)\b|(\d+(?:\.\d+)?)in\b|(\d+)"',
        lambda m: (m.group(1) or m.group(2) or m.group(3)) + "in",
        s,
    )
    s = re.sub(
        r"(\d+(?:\.\d+)?)\s*(?:pcs?|pieces?|counts?|sachets?|bags?|bars?|rolls?|tabs?|capsules?)\b",
        r"\1pc",
        s,
    )
    s = re.sub(r"(\d+)s\b", r"\1pc", s)
    return s


def _singularize_alpha(tok: str) -> str:
    if len(tok) > 4 and tok.endswith("s") and not tok.endswith("ss"):
        return tok[:-1]
    return tok


def extract_product_features(item: Dict) -> Dict:
    """Build normalized brand, token, size, price, offer, and date features."""
    norm = normalize_product_text(item.get("Product", ""))
    raw_toks = TOKEN_RE.findall(norm)
    alpha_toks = [t for t in raw_toks if t[0].isalpha()]

    brand = ""
    if alpha_toks:
        b0 = _singularize_alpha(alpha_toks[0])
        if b0 in TWO_WORD_BRAND_PREFIXES and len(alpha_toks) > 1:
            b1 = _singularize_alpha(alpha_toks[1])
            brand = f"{b0} {b1}"
        else:
            brand = b0

    toks: List[str] = []
    for idx, t in enumerate(raw_toks):
        if idx > 0 and t in FILLER_WORDS:
            continue
        if t[0].isalpha():
            t = _singularize_alpha(t)
        toks.append(t)

    sizes = {t for t in raw_toks if SIZE_RE.match(t)}
    all_nums = {t for t in raw_toks if t[0].isdigit()}

    return {
        "brand": brand,
        "brand_compact": brand.replace(" ", ""),
        "toks": toks,
        "tok_set": set(toks),
        "tok_str": " ".join(toks),
        "sizes": sizes,
        "all_nums": all_nums,
        "offer_pct": parse_offer_pct(item.get("Offer", "")),
        "price": item.get("Price"),
        "date": str(item.get("Fetched_Date", "") or ""),
    }


def brands_match(f1: Dict, f2: Dict) -> bool:
    """Check whether two feature dicts belong to the same brand."""
    b1, b2 = f1["brand"], f2["brand"]
    if not b1 or not b2:
        return False
    if frozenset((b1, b2)) in DISTINCT_BRAND_PAIRS:
        return False
    if b1 == b2 or f1["brand_compact"] == f2["brand_compact"]:
        return True

    t1, t2 = f1["toks"], f2["toks"]
    if len(t1) > 1 and t1[1] == b2 and b2 not in GENERIC_NOUNS and len(b2) >= 4:
        return True
    if len(t2) > 1 and t2[1] == b1 and b1 not in GENERIC_NOUNS and len(b1) >= 4:
        return True

    if (
        " " not in b1
        and " " not in b2
        and len(b1) >= 4
        and len(b2) >= 4
        and abs(len(b1) - len(b2)) <= 1
        and b1[0] == b2[0]
    ):
        if difflib.SequenceMatcher(None, b1, b2).ratio() >= 0.85:
            return True
    return False


def _features_match(f1: Dict, f2: Dict, same_store: bool, same_price: bool) -> bool:
    if not brands_match(f1, f2):
        return False
    s1, s2 = f1["tok_set"], f2["tok_set"]
    if not s1 or not s2:
        return False

    inter = s1 & s2
    ov = len(inter) / min(len(s1), len(s2))
    jacc = len(inter) / len(s1 | s2)
    sz1, sz2 = f1["sizes"], f2["sizes"]
    num_conflict = bool(sz1 and sz2 and not (sz1 & sz2)) or bool(
        f1["all_nums"] and f2["all_nums"] and not (f1["all_nums"] & f2["all_nums"])
    )

    if not same_price:
        if not same_store or num_conflict:
            return False
        if f1["tok_str"] == f2["tok_str"]:
            return True
        if f1["date"] != f2["date"] and jacc >= 0.78:
            return True
        return False

    # Same price (either same store or cross-store)
    if not num_conflict:
        if jacc >= 0.70 or (ov >= 0.82 and min(len(s1), len(s2)) >= 3):
            return True
        if (
            ov >= 0.55
            and difflib.SequenceMatcher(None, f1["tok_str"], f2["tok_str"]).ratio() >= 0.86
        ):
            return True

    # Same store + same price + same/near offer% -> multi-variant twin flyer rules
    if same_store:
        o1, o2 = f1["offer_pct"], f2["offer_pct"]
        same_off = o1 > 0 and o2 > 0 and abs(o1 - o2) <= 0.5
        non_num_inter = {w for w in inter if w[0].isalpha()}
        if same_off and (sz1 & sz2) and len(non_num_inter) >= 2:
            return True
        if same_off and not num_conflict and ov >= 0.65 and len(non_num_inter) >= 2:
            return True
        if same_off and ov >= 0.72 and len(non_num_inter) >= 3:
            return True

    return False


def is_similar_product(
    name1: str,
    name2: str,
    *,
    same_store: bool = False,
    same_price: bool = False,
    offer1: str = "",
    offer2: str = "",
) -> bool:
    """Compare two product titles with brand, unit, and optional variant rules."""
    if not name1 or not name2:
        return False
    f1 = extract_product_features({"Product": name1, "Offer": offer1})
    f2 = extract_product_features({"Product": name2, "Offer": offer2})
    return _features_match(f1, f2, same_store=same_store, same_price=same_price)


def _pixels(img) -> list:
    if hasattr(img, "get_flattened_data"):
        return list(img.get_flattened_data())
    return list(img.getdata())


def _compute_image_signature(image_bytes: bytes) -> Tuple[List[int], List[float]]:
    im = Image.open(io.BytesIO(image_bytes)).convert("RGB")

    def dhash(crop_img) -> int:
        gray = crop_img.convert("L").resize((9, 8), Image.Resampling.LANCZOS)
        px = _pixels(gray)
        bits = 0
        for row in range(8):
            offset = row * 9
            for col in range(8):
                bits = (bits << 1) | (1 if px[offset + col] > px[offset + col + 1] else 0)
        return bits

    w, h = im.size
    dx, dy = max(1, int(w * 0.07)), max(1, int(h * 0.07))
    hashes = [dhash(im)]
    if w > dx * 2 and h > dy * 2:
        hashes.extend(
            [
                dhash(im.crop((dx, dy, w - dx, h - dy))),
                dhash(im.crop((0, dy, w, h))),
                dhash(im.crop((0, 0, w, h - dy))),
                dhash(im.crop((dx, 0, w, h))),
                dhash(im.crop((0, 0, w - dx, h))),
            ]
        )

    small = im.resize((48, 48), Image.Resampling.BILINEAR)
    bins = [0] * 64
    for r, g, b in _pixels(small):
        bins[(r >> 6) * 16 + (g >> 6) * 4 + (b >> 6)] += 1
    total = sum(bins) or 1
    hist = [count / total for count in bins]
    return hashes, hist


def _fetch_image_signature(
    url: str,
) -> Tuple[str, Optional[Tuple[List[int], List[float]]]]:
    try:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 Chrome/124.0.0.0 Safari/537.36"
                )
            },
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            return url, _compute_image_signature(resp.read())
    except Exception:
        return url, None


def deduplicate_products(
    products: List[Dict],
    *,
    enable_visual_check: bool = True,
    max_visual_workers: int = 6,
) -> List[Dict]:
    """Deduplicate grocery deals using normalized text/variant rules + optional visual flyer matching."""
    if not products:
        return []

    ordered = sorted(
        (dict(item) for item in products),
        key=lambda d: (
            str(d.get("Fetched_Date", "") or ""),
            parse_offer_pct(d.get("Offer", "")),
            len(str(d.get("Product", "") or "")),
        ),
        reverse=True,
    )

    merged: List[Dict] = []
    merged_feats: List[Dict] = []
    merged_store_keys: List[Set[str]] = []

    for item in ordered:
        stores_list = split_stores(item.get("Store", ""))
        item["Store"] = format_stores(stores_list)
        item_skeys = {s.lower() for s in stores_list}
        f_item = extract_product_features(item)
        is_dup = False

        for idx, existing in enumerate(merged):
            ex_skeys = merged_store_keys[idx]
            overlap = item_skeys & ex_skeys
            same_price = item.get("Price") == existing.get("Price")
            if not overlap and not same_price:
                continue

            if not _features_match(
                f_item,
                merged_feats[idx],
                same_store=bool(overlap),
                same_price=same_price,
            ):
                continue

            if overlap and not same_price:
                remaining = [s for s in stores_list if s.lower() not in ex_skeys]
                if not remaining:
                    is_dup = True
                    break
                stores_list = remaining
                item["Store"] = format_stores(stores_list)
                item_skeys = {s.lower() for s in stores_list}
            else:
                existing["Store"] = format_stores(
                    split_stores(existing.get("Store", "")) + stores_list
                )
                merged_store_keys[idx] = {
                    s.lower() for s in split_stores(existing["Store"])
                }
                is_dup = True
                break

        if not is_dup:
            merged.append(item)
            merged_feats.append(f_item)
            merged_store_keys.append(item_skeys)

    if not enable_visual_check or Image is None:
        if enable_visual_check and Image is None:
            log.warning("Pillow not installed; skipping Layer 2 visual flyer check.")
        return merged

    # Layer 2: Visual check for remaining candidate pairs sharing
    # (overlapping store, same price, same/near offer%, same brand)
    vis_cands: List[Tuple[int, int]] = []
    vis_urls: Set[str] = set()
    for i in range(len(merged)):
        for j in range(i + 1, len(merged)):
            if merged[i].get("Price") != merged[j].get("Price"):
                continue
            if not (merged_store_keys[i] & merged_store_keys[j]):
                continue
            o1 = merged_feats[i]["offer_pct"]
            o2 = merged_feats[j]["offer_pct"]
            if not (o1 > 0 and o2 > 0 and abs(o1 - o2) <= 0.5):
                continue
            if not brands_match(merged_feats[i], merged_feats[j]):
                continue
            u1 = str(merged[i].get("Image_URL", "") or "").strip()
            u2 = str(merged[j].get("Image_URL", "") or "").strip()
            if not u1 or not u2:
                continue
            vis_cands.append((i, j))
            vis_urls.add(u1)
            vis_urls.add(u2)

    if not vis_cands:
        return merged

    log.info(
        "Layer 2 visual check: inspecting %d candidate pairs across %d images...",
        len(vis_cands),
        len(vis_urls),
    )
    sigs: Dict[str, Tuple[List[int], List[float]]] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_visual_workers) as pool:
        for url, sig in pool.map(_fetch_image_signature, sorted(vis_urls)):
            if sig is not None:
                sigs[url] = sig

    dropped = [False] * len(merged)
    visual_removed = 0
    for i, j in vis_cands:
        if dropped[i] or dropped[j]:
            continue
        sa = sigs.get(str(merged[i].get("Image_URL", "") or "").strip())
        sb = sigs.get(str(merged[j].get("Image_URL", "") or "").strip())
        if not sa or not sb:
            continue

        full_d = (sa[0][0] ^ sb[0][0]).bit_count()
        crop_d = min((h1 ^ h2).bit_count() for h1 in sa[0] for h2 in sb[0])
        color_sim = sum(min(c1, c2) for c1, c2 in zip(sa[1], sb[1]))

        if (full_d <= 10 and color_sim >= 0.80) or (crop_d <= 8 and color_sim >= 0.88):
            merged[i]["Store"] = format_stores(
                split_stores(merged[i].get("Store", ""))
                + split_stores(merged[j].get("Store", ""))
            )
            merged_store_keys[i] = {
                s.lower() for s in split_stores(merged[i]["Store"])
            }
            dropped[j] = True
            visual_removed += 1

    if visual_removed:
        log.info("Layer 2 visual check removed %d twin-flyer duplicates.", visual_removed)

    return [item for idx, item in enumerate(merged) if not dropped[idx]]
