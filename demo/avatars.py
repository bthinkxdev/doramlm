"""Illustrated profile pictures for invented members, drawn here so no real person's photo is used."""

from __future__ import annotations

import io
import random

from PIL import Image, ImageDraw

SIZE = 1024
BACKGROUNDS = ["#dbeafe", "#fde68a", "#fbcfe8", "#bbf7d0", "#e9d5ff", "#fed7aa", "#bae6fd", "#fecaca", "#d9f99d", "#c7d2fe"]
SKINS = ["#f1c9a5", "#e0ac84", "#c68642", "#a8693a", "#8d5524", "#6f4423", "#d9a07a"]
HAIR_DARK = ["#1c1410", "#2b1d14", "#3a281c", "#111111", "#4a3322"]
HAIR_LIGHT = ["#6b6b6b", "#8a8a8a", "#a9a9a9"]
SHIRTS = ["#174c3c", "#1f4aa8", "#9a4a17", "#6b2f86", "#a12a3c", "#1c6577", "#374151", "#b45309", "#0f766e", "#7c3aed"]


def _shade(color: str, amount: int) -> str:
    value = color.lstrip("#")
    channels = [max(0, min(255, int(value[i : i + 2], 16) + amount)) for i in (0, 2, 4)]
    return "#%02x%02x%02x" % tuple(channels)


def _box(left: float, top: float, right: float, bottom: float) -> tuple[float, float, float, float]:
    return (SIZE * left, SIZE * top, SIZE * right, SIZE * bottom)


def draw_avatar(seed: int, *, female: bool, mature: bool = False) -> bytes:
    """A head-and-shoulders portrait as JPEG bytes. The same seed always gives the same face."""
    rng = random.Random(seed)
    skin = rng.choice(SKINS)
    hair = rng.choice(HAIR_LIGHT if mature and rng.random() < 0.5 else HAIR_DARK)
    shirt = rng.choice(SHIRTS)
    image = Image.new("RGB", (SIZE, SIZE), rng.choice(BACKGROUNDS))
    draw = ImageDraw.Draw(image)

    # Shoulders and clothing.
    draw.ellipse(_box(0.10, 0.70, 0.90, 1.40), fill=shirt)
    if female and rng.random() < 0.6:
        draw.arc(_box(0.20, 0.72, 0.80, 1.30), 200, 340, fill=_shade(shirt, 50), width=14)  # a scarf line
    else:
        draw.polygon([(SIZE * 0.42, SIZE * 0.72), (SIZE * 0.58, SIZE * 0.72), (SIZE * 0.5, SIZE * 0.84)], fill=_shade(skin, -10))
    # Neck.
    draw.rounded_rectangle(_box(0.43, 0.54, 0.57, 0.74), radius=30, fill=_shade(skin, -20))

    style = rng.choice(["long", "bun", "bob", "wavy"]) if female else rng.choice(["short", "side", "crop", "bald"])
    # Hair behind the head.
    if style in ("long", "wavy"):
        draw.rounded_rectangle(_box(0.25, 0.16, 0.75, 0.84 if style == "long" else 0.74), radius=150, fill=hair)
    elif style == "bob":
        draw.rounded_rectangle(_box(0.26, 0.17, 0.74, 0.64), radius=120, fill=hair)
    elif style == "bun":
        draw.ellipse(_box(0.42, 0.06, 0.58, 0.22), fill=hair)

    # Ears and head.
    for left in (0.295, 0.675):
        draw.ellipse(_box(left, 0.36, left + 0.03, 0.44), fill=_shade(skin, -12))
    draw.ellipse(_box(0.31, 0.19, 0.69, 0.63), fill=skin)

    # Hair on top.
    if style != "bald":
        if style in ("side", "bob", "wavy"):
            draw.pieslice(_box(0.29, 0.14, 0.71, 0.52), 168, 360, fill=hair)
            draw.polygon([(SIZE * 0.31, SIZE * 0.33), (SIZE * 0.52, SIZE * 0.22), (SIZE * 0.31, SIZE * 0.4)], fill=hair)
        else:
            draw.pieslice(_box(0.30, 0.14, 0.70, 0.50), 180, 360, fill=hair)

    # Face.
    for left in (0.40, 0.575):
        draw.ellipse(_box(left, 0.395, left + 0.035, 0.425), fill="#1f1a17")
        draw.line([(SIZE * (left - 0.012), SIZE * 0.375), (SIZE * (left + 0.05), SIZE * 0.372)], fill=_shade(hair, 10), width=10)
    draw.line([(SIZE * 0.5, SIZE * 0.42), (SIZE * 0.485, SIZE * 0.49), (SIZE * 0.515, SIZE * 0.49)], fill=_shade(skin, -45), width=6)
    draw.arc(_box(0.43, 0.48, 0.57, 0.57), 20, 160, fill="#7a2e2e" if female else "#5b2a22", width=9)
    if female and rng.random() < 0.5:
        draw.ellipse(_box(0.488, 0.30, 0.512, 0.325), fill="#b91c1c")  # a bindi
    if not female and rng.random() < 0.35:
        draw.chord(_box(0.34, 0.45, 0.66, 0.70), 0, 180, fill=_shade(hair, 5))  # a beard
        draw.arc(_box(0.43, 0.48, 0.57, 0.57), 20, 160, fill="#f5d5c8", width=9)
    if rng.random() < 0.3:
        for left in (0.375, 0.55):
            draw.ellipse(_box(left, 0.375, left + 0.075, 0.45), outline="#2a2a2a", width=9)
        draw.line([(SIZE * 0.45, SIZE * 0.405), (SIZE * 0.55, SIZE * 0.405)], fill="#2a2a2a", width=8)

    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=90)
    return buffer.getvalue()
