"""
Icons for shop categories. Each key is a symbol in static/store/icons.svg.

An administrator can pick one on the category; otherwise it is chosen from the category's name.
"""

from __future__ import annotations

import re

DEFAULT_ICON = "basket"

CATEGORY_ICONS: tuple[tuple[str, str], ...] = (
    ("basket", "Grocery basket (general)"),
    ("cleaning", "Cleaning supplies"),
    ("laundry", "Laundry"),
    ("kitchen", "Kitchen and cookware"),
    ("utensils", "Utensils and tableware"),
    ("bath", "Bathroom"),
    ("personal", "Personal care"),
    ("paper", "Tissue and paper goods"),
    ("pest", "Pest control"),
    ("storage", "Storage and containers"),
    ("electrical", "Electricals and batteries"),
    ("pooja", "Pooja needs"),
    ("staples", "Rice, flour, oil and spices"),
    ("produce", "Fruit and vegetables"),
    ("dairy", "Dairy"),
    ("snacks", "Snacks"),
    ("drinks", "Drinks"),
    ("baby", "Baby care"),
    ("pet", "Pet care"),
    ("stationery", "Stationery"),
    ("decor", "Home furnishing and decor"),
    ("tools", "Tools and hardware"),
)

# Checked in this order; the first match wins ("dish wash soap" is cleaning, not personal care).
_KEYWORDS: tuple[tuple[str, str], ...] = (
    ("laundry", r"laundry|detergent|fabric|washing"),
    ("pest", r"pest|mosquito|insect|repellent"),
    ("cleaning", r"clean|dish|floor|toilet|disinfect|mop|broom|scrub"),
    ("pooja", r"pooja|puja|incense|agarbatti|camphor|diya"),
    ("baby", r"baby|diaper|infant"),
    ("pet", r"pets?\b|dog|cat food"),
    ("paper", r"tissue|paper|napkin|foil|disposable"),
    ("personal", r"personal|soap|shampoo|oral|tooth|skin|hair|hygiene|beauty|grooming"),
    ("bath", r"bath|shower|towel"),
    ("utensils", r"utensil|cutlery|tableware|crockery|steel"),
    ("storage", r"storage|container|organi[sz]|bin\b|basket|bag"),
    ("kitchen", r"kitchen|cook|appliance"),
    ("electrical", r"electric|bulb|light|batter|extension"),
    ("staples", r"rice|atta|flour|dal|pulse|oil\b|ghee|spice|masala|salt|sugar|staple|grain"),
    ("produce", r"fruit|vegetable|fresh"),
    ("dairy", r"dairy|milk|curd|paneer|butter|cheese"),
    ("snacks", r"snack|biscuit|cookie|chocolate|namkeen|sweet|instant|noodle|breakfast"),
    ("drinks", r"drink|beverage|juice|tea\b|coffee|water"),
    ("stationery", r"stationery|school|office|pen\b|notebook"),
    ("tools", r"tool|hardware|garden"),
    ("decor", r"decor|furnish|curtain|bed|home\b|furniture"),
)
_COMPILED = tuple((icon, re.compile(rf"\b(?:{words})", re.IGNORECASE)) for icon, words in _KEYWORDS)
_KNOWN = {key for key, _ in CATEGORY_ICONS}


def icon_for(category) -> str:
    """The category's chosen icon, else one guessed from its name."""
    if category.icon in _KNOWN:
        return category.icon
    for icon, pattern in _COMPILED:
        if pattern.search(category.name):
            return icon
    return DEFAULT_ICON
