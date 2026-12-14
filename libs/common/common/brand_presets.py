"""Brand presets the Shop form offers: font pairings, colour palettes, tones, categories.

One source of truth for three places: the worker renders with these pairings
(worker/renderers/fonts.py), the API serves them (`GET /api/v1/brand-presets`), and the
dashboard turns them into pickable cards and swatches, so a shop owner never has to
know a font name or a hex code to get a good-looking brand.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

CUSTOM_PAIRING = "custom"  # headline font picked by hand, the rest by tone


@dataclass(frozen=True)
class FontPairing:
    id: str
    label: str
    display: str  # headlines
    body: str  # sublines, buttons, shop name
    accent: str | None  # handwritten flourishes, or None
    description: str


FONT_PAIRINGS: dict[str, FontPairing] = {
    p.id: p
    for p in (
        FontPairing("friendly", "Friendly", "Poppins", "Nunito", "Caveat",
                    "Round and warm. Cafes, bakeries, everyday shops."),
        FontPairing("premium", "Elegant", "Playfair Display", "Inter", None,
                    "Classic serif. Boutiques, jewellers, fine dining."),
        FontPairing("playful", "Playful", "Baloo 2", "Nunito", "Caveat",
                    "Bubbly and fun. Sweets, ice cream, toys."),
        FontPairing("bold", "Bold", "Anton", "Montserrat", None,
                    "Tall capitals that shout. Gyms, sports, big sales."),
        FontPairing("modern", "Modern", "Space Grotesk", "Inter", None,
                    "Clean and techy. Electronics, studios, services."),
        FontPairing("traditional", "Traditional", "DM Serif Display", "Nunito", "Caveat",
                    "Heritage feel. Sweet shops, tailors, florists."),
    )
}  # fmt: skip

# Headline fonts for the "custom" pairing (all bundled in the worker).
HEADLINE_FONTS = (
    "Poppins", "Montserrat", "Space Grotesk", "Baloo 2", "Anton", "Bebas Neue",
    "Playfair Display", "DM Serif Display", "Inter", "Nunito", "Caveat",
)  # fmt: skip


@dataclass(frozen=True)
class Palette:
    name: str
    primary: str  # background of brand-scheme posts
    secondary: str  # accent: badges, buttons, highlighted words (>= 3:1 on primary)
    suits: tuple[str, ...]  # category keywords this palette is recommended for


PALETTES: tuple[Palette, ...] = (
    Palette("Masala chai", "#7B3F00", "#F5DEB3", ("cafe", "tea", "chai", "bakery", "snack")),
    Palette("Espresso", "#3B2418", "#E8B04B", ("cafe", "coffee", "bakery", "dessert")),
    Palette("Saffron", "#C2410C", "#FFF1DC", ("sweet", "mithai", "restaurant", "food", "festive")),
    Palette("Mango", "#F2A900", "#4A2A05", ("juice", "ice cream", "dessert", "fruit", "snack")),
    Palette("Rose", "#B0174E", "#FFE3EC", ("florist", "flower", "salon", "beauty", "gift", "cake")),
    Palette("Jasmine", "#1E5631", "#F2C14E", ("florist", "plant", "organic", "grocery", "farm")),
    Palette("Peacock", "#0B4F6C", "#F4D35E", ("boutique", "saree", "fashion", "tailor", "textile")),
    Palette("Royal gold", "#1F1A17", "#D4AF37", ("jewel", "premium", "luxury", "watch", "perfume")),
    Palette("Night run", "#16193A", "#FF6B6B", ("gym", "fitness", "sport", "electronics", "game")),
    Palette("Mint", "#0F766E", "#E6FFFA", ("pharmacy", "clinic", "dental", "spa", "salon")),
    Palette("Berry", "#4A1C40", "#F7B2BD", ("bakery", "cake", "chocolate", "dessert", "gift")),
    Palette("Coconut grove", "#2D6A4F", "#FEFAE0", ("restaurant", "kerala", "spice", "organic")),
)  # fmt: skip

TONES = (
    ("friendly", "Warm and welcoming, like talking to a regular"),
    ("playful", "Light, witty, a little cheeky"),
    ("premium", "Calm, refined, understated"),
    ("bold", "Loud, urgent, high energy"),
    ("modern", "Crisp and to the point"),
    ("traditional", "Heritage, family, festivals"),
)

CATEGORIES = (
    "cafe", "bakery", "restaurant", "sweet shop", "ice cream", "salon", "gym", "florist",
    "boutique", "jewellery", "grocery", "pharmacy",
)  # fmt: skip


def presets() -> dict:
    """Everything the Shop form needs, as plain JSON-ready data."""
    return {
        "font_pairings": [asdict(p) for p in FONT_PAIRINGS.values()],
        "headline_fonts": list(HEADLINE_FONTS),
        "palettes": [asdict(p) | {"suits": list(p.suits)} for p in PALETTES],
        "tones": [{"id": tone, "description": text} for tone, text in TONES],
        "categories": list(CATEGORIES),
    }
