"""Demo catalog for `make seed`: 48 products in 6 categories under a two-level tree.

Plain data only; apps/catalog/services.py `seed_catalog` writes it. Names are generic (no real
brands). Prices are in taka here for readability and converted to paisa when seeded. Stock levels
are spread on purpose: plenty, low (≤ 5, "Only N left") and sold out, so every CAT-5 label and
the in-stock filter have something to show.
"""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class SeedVariant:
    attributes: dict[str, str]
    price_taka: int
    stock: int
    compare_at_taka: int | None = None


@dataclass(frozen=True)
class SeedProduct:
    name: str
    description: str
    variants: list[SeedVariant]
    colour: str  # placeholder image background (hex)
    image_count: int = 1


@dataclass(frozen=True)
class SeedCategory:
    slug: str
    name: str
    parent_slug: str | None = None
    products: list[SeedProduct] = field(default_factory=list)


def _v(price: int, stock: int, compare_at: int | None = None, **attributes: str) -> SeedVariant:
    return SeedVariant(
        attributes=attributes, price_taka=price, stock=stock, compare_at_taka=compare_at
    )


def _p(
    name: str, description: str, colour: str, *variants: SeedVariant, images: int = 1
) -> SeedProduct:
    return SeedProduct(
        name=name,
        description=description,
        variants=list(variants),
        colour=colour,
        image_count=images,
    )


CATEGORIES: list[SeedCategory] = [
    # Top level (no products of their own)
    SeedCategory("electronics", "Electronics"),
    SeedCategory("fashion", "Fashion"),
    # Electronics → Phones
    SeedCategory(
        "phones",
        "Phones",
        "electronics",
        [
            _p(
                "Nova 5G Smartphone",
                "6.6-inch display, 5000 mAh battery and a 50 MP camera.",
                "#1f3a5f",
                _v(24_999, 12, colour="Midnight"),
                _v(24_999, 3, colour="Silver"),
                images=2,
            ),
            _p(
                "Nova Lite Smartphone",
                "Everyday phone with a big battery and dual SIM.",
                "#2e6f95",
                _v(13_499, 20, 14_999, colour="Blue"),
                _v(13_499, 0, 14_999, colour="Black"),
            ),
            _p(
                "Orbit Pro Smartphone",
                "Flagship performance, AMOLED screen, 120 Hz.",
                "#0b1d33",
                _v(54_999, 4, storage="128 GB"),
                _v(61_999, 2, storage="256 GB"),
            ),
            _p(
                "Pocket Feature Phone",
                "Long-lasting button phone with FM radio and torch.",
                "#7a7a7a",
                _v(1_650, 40),
            ),
            _p(
                "Rugged Field Phone",
                "Water and dust resistant, 7000 mAh battery.",
                "#3c4f3a",
                _v(18_900, 0),
            ),
            _p(
                "Nova Mini Smartphone",
                "Compact 5.8-inch phone that fits one hand.",
                "#6d4c8d",
                _v(16_500, 9),
                images=2,
            ),
            _p(
                "Spark Kids Phone",
                "Simple smartphone with parental controls.",
                "#e07a5f",
                _v(8_990, 15, 9_990),
            ),
            _p(
                "Orbit Fold",
                "Foldable phone with a 7.6-inch inner screen.",
                "#14213d",
                _v(129_000, 1),
            ),
        ],
    ),
    # Electronics → Audio
    SeedCategory(
        "audio",
        "Audio",
        "electronics",
        [
            _p(
                "Wave Wireless Earbuds",
                "Bluetooth 5.3 earbuds with 30-hour case battery.",
                "#264653",
                _v(2_490, 30, 2_990, colour="Black"),
                _v(2_490, 5, 2_990, colour="White"),
            ),
            _p(
                "Bass Over-Ear Headphones",
                "Closed-back headphones with active noise cancelling.",
                "#2a9d8f",
                _v(6_800, 8),
            ),
            _p(
                "Pulse Bluetooth Speaker",
                "Portable speaker, splash-proof, 12 hours of play.",
                "#e9c46a",
                _v(3_200, 25),
                images=2,
            ),
            _p(
                "Studio Wired Earphones",
                "In-ear earphones with a mic and 3.5 mm jack.",
                "#f4a261",
                _v(450, 100),
            ),
            _p(
                "Home Soundbar 2.1",
                "120 W soundbar with a wireless subwoofer.",
                "#264653",
                _v(14_500, 0),
            ),
            _p(
                "Neck Band Earphones",
                "Magnetic neckband earphones for workouts.",
                "#e76f51",
                _v(1_150, 4),
            ),
            _p(
                "Party Speaker XL",
                "Loud tower speaker with lights and karaoke mic input.",
                "#1d3557",
                _v(18_000, 6, 21_000),
            ),
            _p(
                "Kids Volume-Safe Headphones",
                "Volume limited to 85 dB, foldable.",
                "#a8dadc",
                _v(1_800, 18),
            ),
        ],
    ),
    # Fashion → Men
    SeedCategory(
        "men",
        "Men",
        "fashion",
        [
            _p(
                "Cotton Panjabi",
                "Breathable cotton panjabi for everyday and Eid.",
                "#bc6c25",
                _v(1_850, 10, size="M"),
                _v(1_850, 6, size="L"),
                _v(1_850, 0, size="XL"),
                images=2,
            ),
            _p(
                "Linen Shirt",
                "Relaxed linen shirt, ideal for humid summers.",
                "#dda15e",
                _v(1_490, 14, size="M"),
                _v(1_490, 3, size="L"),
            ),
            _p(
                "Slim Chino Trousers",
                "Stretch cotton chinos with a tapered leg.",
                "#606c38",
                _v(1_690, 12, size="32"),
                _v(1_690, 9, size="34"),
            ),
            _p(
                "Polo T-Shirt",
                "Pique cotton polo with a ribbed collar.",
                "#283618",
                _v(690, 40, 850, size="M"),
                _v(690, 35, 850, size="L"),
            ),
            _p(
                "Leather Sandals",
                "Hand-stitched leather sandals.",
                "#7f5539",
                _v(2_200, 5, size="41"),
                _v(2_200, 0, size="42"),
            ),
            _p(
                "Winter Hoodie",
                "Fleece-lined hoodie with a kangaroo pocket.",
                "#344e41",
                _v(1_990, 0, size="L"),
            ),
            _p("Lungi (Checked)", "Soft cotton lungi in a classic check.", "#3a5a40", _v(420, 60)),
            _p(
                "Formal Leather Belt",
                "Genuine leather belt with a steel buckle.",
                "#582f0e",
                _v(890, 22),
            ),
        ],
    ),
    # Fashion → Women
    SeedCategory(
        "women",
        "Women",
        "fashion",
        [
            _p(
                "Jamdani Saree",
                "Handwoven jamdani saree with a traditional motif.",
                "#9d0208",
                _v(8_500, 2),
                images=2,
            ),
            _p(
                "Cotton Salwar Kameez",
                "Three-piece printed salwar kameez.",
                "#d00000",
                _v(2_350, 12, size="M"),
                _v(2_350, 7, size="L"),
            ),
            _p(
                "Embroidered Kurti",
                "Mid-length kurti with hand embroidery.",
                "#e85d04",
                _v(1_450, 16, 1_750, size="S"),
                _v(1_450, 4, 1_750, size="M"),
            ),
            _p(
                "Silk Hijab",
                "Lightweight silk-blend hijab.",
                "#f48c06",
                _v(550, 50, colour="Maroon"),
                _v(550, 0, colour="Navy"),
            ),
            _p(
                "Leather Handbag",
                "Structured handbag with an inner zip pocket.",
                "#370617",
                _v(3_900, 6),
            ),
            _p(
                "Comfort Flats",
                "Cushioned flats for all-day wear.",
                "#6a040f",
                _v(1_250, 9, size="37"),
                _v(1_250, 11, size="38"),
            ),
            _p("Winter Shawl", "Warm woollen shawl with tassels.", "#03071e", _v(1_600, 0)),
            _p(
                "Cotton Nightwear Set",
                "Soft two-piece nightwear set.",
                "#ffba08",
                _v(980, 25, size="M"),
            ),
        ],
    ),
    # Top level with products: Home & Kitchen
    SeedCategory(
        "home-kitchen",
        "Home & Kitchen",
        None,
        [
            _p(
                "Non-Stick Fry Pan 26 cm",
                "Granite-coated pan, PFOA free.",
                "#495057",
                _v(1_350, 30),
            ),
            _p(
                "Pressure Cooker 5 L",
                "Aluminium pressure cooker with a safety valve.",
                "#6c757d",
                _v(2_750, 10, 3_100),
            ),
            _p(
                "Rice Cooker 1.8 L",
                "Automatic rice cooker with keep-warm.",
                "#adb5bd",
                _v(3_400, 4),
            ),
            _p(
                "Electric Kettle 1.7 L",
                "Stainless steel kettle with auto shut-off.",
                "#343a40",
                _v(1_550, 20),
                images=2,
            ),
            _p(
                "Ceramic Dinner Set (24 pcs)",
                "Microwave-safe ceramic dinner set.",
                "#ced4da",
                _v(5_900, 0),
            ),
            _p(
                "Steel Water Bottle 1 L",
                "Double-walled bottle, keeps drinks cold for 24 h.",
                "#212529",
                _v(750, 45, colour="Steel"),
                _v(750, 12, colour="Green"),
            ),
            _p(
                "Cotton Bedsheet Set (Double)",
                "Bedsheet with two pillow covers.",
                "#8d99ae",
                _v(1_890, 8),
            ),
            _p(
                "Blender 3-Jar 750 W",
                "Blender and grinder with three jars.",
                "#2b2d42",
                _v(4_600, 5, 5_200),
            ),
        ],
    ),
    # Top level with products: Books
    SeedCategory(
        "books",
        "Books",
        None,
        [
            _p(
                "Learn Python in Bangla",
                "A beginner's guide to programming, with exercises.",
                "#2d6a4f",
                _v(480, 30),
            ),
            _p(
                "History of Bengal",
                "A readable history from ancient times to 1971.",
                "#40916c",
                _v(650, 12),
            ),
            _p(
                "Children's Rhymes Collection",
                "Illustrated rhymes for young readers.",
                "#52b788",
                _v(320, 0),
            ),
            _p(
                "Cooking at Home",
                "Everyday Bangladeshi recipes, step by step.",
                "#74c69d",
                _v(550, 18, 650),
            ),
            _p(
                "DevOps Handbook (Bangla Edition)",
                "Containers, CI/CD and cloud basics.",
                "#1b4332",
                _v(890, 3),
            ),
            _p("Poetry Anthology", "Classic and modern Bangla poems.", "#081c15", _v(420, 22)),
            _p(
                "Business Mathematics",
                "Textbook for HSC and university students.",
                "#95d5b2",
                _v(380, 40),
            ),
            _p(
                "English Grammar Made Easy",
                "Rules, examples and practice tests.",
                "#b7e4c7",
                _v(300, 2),
            ),
        ],
    ),
]
