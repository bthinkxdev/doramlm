"""A small household-goods catalogue with generated pictures, and the earning rules it carries."""

from __future__ import annotations

import io
import textwrap
from decimal import Decimal

from django.core.files.base import ContentFile
from PIL import Image, ImageDraw, ImageFont

from catalog.models import Category, Product, ProductImage
from compensation.models import ProductCompensation

# (category, slug icon, [(name, pack, price, mrp, colour)])
CATALOGUE = [
    ("Cleaning", "cleaning", [
        ("Floor Cleaner Citrus", "1 L", "189.00", "229.00", "#e8a317"),
        ("Dishwash Liquid Lemon", "750 ml", "99.00", "120.00", "#5aa02c"),
        ("Toilet Cleaner Power", "1 L", "165.00", "190.00", "#2f6fd1"),
    ]),
    ("Laundry", "laundry", [
        ("Detergent Powder Fresh", "4 kg", "649.00", "799.00", "#3b82d6"),
        ("Fabric Conditioner Bloom", "860 ml", "235.00", "260.00", "#c0489f"),
        ("Stain Remover Spray", "400 ml", "149.00", "180.00", "#e0603f"),
    ]),
    ("Kitchen", "kitchen", [
        ("Steel Storage Container Set", "Set of 6", "1299.00", "1999.00", "#8a8f98"),
        ("Non-Stick Cookware Starter", "3 piece", "1799.00", "2599.00", "#2d2f36"),
        ("Sponge Scrubber", "Pack of 5", "75.00", "90.00", "#e6c627"),
    ]),
    ("Home Care Kits", "home", [
        ("Home Care Starter Kit", "9 items", "1499.00", "2150.00", "#174c3c"),
        ("Family Care Combo", "14 items", "2499.00", "3499.00", "#0f766e"),
        ("Fresh Home Essentials", "6 items", "899.00", "1190.00", "#7c3aed"),
    ]),
]
STARTER_KIT = "Home Care Starter Kit"


def _font(size: int):
    for path in ("C:/Windows/Fonts/arialbd.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "arial.ttf"):
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default(size)


def _shade(color: str, amount: int) -> str:
    value = color.lstrip("#")
    return "#%02x%02x%02x" % tuple(max(0, min(255, int(value[i : i + 2], 16) + amount)) for i in (0, 2, 4))


def product_picture(name: str, pack: str, color: str) -> bytes:
    """A pack on a plain background, labelled with its name."""
    size = 900
    image = Image.new("RGB", (size, size), "#f6f7f6")
    draw = ImageDraw.Draw(image)
    draw.ellipse((150, 760, 750, 840), fill="#e3e6e3")
    draw.rounded_rectangle((250, 150, 650, 790), radius=60, fill=color)
    draw.rounded_rectangle((250, 150, 650, 330), radius=60, fill=_shade(color, -25))
    draw.rectangle((380, 70, 520, 160), fill=_shade(color, -50))
    draw.rounded_rectangle((290, 380, 610, 700), radius=24, fill="#ffffff")
    lines = textwrap.wrap(name, 14)[:3]
    y = 410
    for line in lines:
        draw.text((450, y), line, fill="#1c2321", font=_font(40), anchor="ma")
        y += 52
    draw.text((450, 650), pack, fill=_shade(color, -20), font=_font(34), anchor="ma")
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=88)
    return buffer.getvalue()


def build_catalogue() -> list[Product]:
    """Create the products (once), with images and earning eligibility."""
    products = []
    for category_name, icon, items in CATALOGUE:
        category, _ = Category.objects.get_or_create(
            slug=category_name.lower().replace(" ", "-"), defaults={"name": category_name, "icon": icon}
        )
        for name, pack, price, mrp, color in items:
            slug = name.lower().replace(" ", "-")
            product = Product.objects.filter(slug=slug).first()
            if product is None:
                product = Product.objects.create(
                    name=name, slug=slug, sku=slug.upper()[:48], pack_size=pack, category=category,
                    base_price=Decimal(price), mrp=Decimal(mrp), purchase_price=Decimal(price) * Decimal("0.55"),
                    stock_quantity=100000, country_of_origin="India",
                    manufacturer_details="Dora Home Products, Industrial Estate, Edayar, Kerala 683502",
                )
                picture = ProductImage(product=product, is_primary=True, alt_text=name)
                picture.image.save(f"{slug}.jpg", ContentFile(product_picture(name, pack, color)), save=False)
                picture.save()
                paise = int(Decimal(price) * 100)
                ProductCompensation.objects.create(
                    product=product, referral_eligible=True, binary_eligible=True,
                    commissionable_bps=9000, bv_paise=int(paise * 0.7), pv=max(1, int(Decimal(price) / 10)),
                )
            products.append(product)
    return products
