"""Phase 8: colour tokens meet WCAG 2.2 AA contrast (SPEC §4 accessibility: "sufficient
contrast"), and the style guide shows the values that tokens.css really has."""

import re
from pathlib import Path

import pytest
from django.conf import settings

from config.styleguide import COLOURS

TOKENS = Path(settings.BASE_DIR) / "static" / "css" / "tokens.css"


def _tokens() -> dict[str, str]:
    text = TOKENS.read_text(encoding="utf-8")
    return {
        name: value.lower()
        for name, value in re.findall(r"(--color-[a-z-]+):\s*(#[0-9a-fA-F]{6})", text)
    }


def _luminance(hex_colour: str) -> float:
    def channel(c: int) -> float:
        s = c / 255
        return s / 12.92 if s <= 0.04045 else ((s + 0.055) / 1.055) ** 2.4

    r, g, b = (int(hex_colour[i : i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)


def contrast(a: str, b: str) -> float:
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


WHITE = "#ffffff"
TEXT = 4.5  # normal text
UI = 3.0  # input borders, focus ring, large text

# (foreground, background, minimum ratio): every pair the CSS uses. A token name or a hex literal.
PAIRS = [
    ("--color-text", "--color-surface", TEXT),
    ("--color-text", "--color-bg", TEXT),
    ("--color-text-muted", "--color-surface", TEXT),
    ("--color-text-muted", "--color-bg", TEXT),
    ("--color-text-muted", "--color-surface-muted", TEXT),  # table heads, card footers
    ("--color-brand", "--color-surface", TEXT),  # links
    ("--color-brand", "--color-bg", TEXT),
    ("--color-brand", "--color-brand-subtle", TEXT),  # selected category, radio card
    (WHITE, "--color-brand", TEXT),  # primary button
    (WHITE, "--color-brand-hover", TEXT),
    (WHITE, "--color-brand-active", TEXT),
    (WHITE, "--color-danger-solid", TEXT),  # danger button
    (WHITE, "--color-danger-text", TEXT),  # danger button hover
    ("--color-accent", "--color-surface", TEXT),  # sale price
    ("--color-accent", "--color-accent-subtle", TEXT),  # sale badge
    ("--color-success-text", "--color-success-bg", TEXT),
    ("--color-warning-text", "--color-warning-bg", TEXT),
    ("--color-danger-text", "--color-danger-bg", TEXT),
    ("--color-danger-text", "--color-surface", TEXT),  # field errors
    ("--color-info-text", "--color-info-bg", TEXT),
    ("--color-neutral-text", "--color-neutral-bg", TEXT),
    # Option chips on the product page: stock text and sale price, on a chip and on a selected chip.
    ("--color-success-text", "--color-surface", TEXT),
    ("--color-success-text", "--color-brand-subtle", TEXT),
    ("--color-warning-text", "--color-surface", TEXT),
    ("--color-warning-text", "--color-brand-subtle", TEXT),
    ("--color-accent", "--color-brand-subtle", TEXT),
    ("--color-text", "--color-brand-subtle", TEXT),
    ("--color-neutral-text", "--color-surface-muted", TEXT),  # out-of-stock chip
    ("--color-border-strong", "--color-surface", UI),  # input borders
    ("--color-brand", "--color-surface", UI),  # focus ring
]


def _resolve(tokens: dict[str, str], ref: str) -> str:
    return ref if ref.startswith("#") else tokens[ref]


@pytest.mark.parametrize(
    ("fg", "bg", "minimum"), PAIRS, ids=[f"{fg} on {bg}" for fg, bg, _ in PAIRS]
)
def test_contrast_meets_wcag_aa(fg: str, bg: str, minimum: float) -> None:
    tokens = _tokens()
    ratio = contrast(_resolve(tokens, fg), _resolve(tokens, bg))
    assert ratio >= minimum, f"{fg} on {bg}: {ratio:.2f}:1 < {minimum}:1"


def test_contrast_helper_matches_known_values() -> None:
    assert contrast("#000000", "#ffffff") == pytest.approx(21.0)
    assert contrast("#777777", "#ffffff") == pytest.approx(4.48, abs=0.01)


def test_style_guide_swatches_match_tokens_css() -> None:
    tokens = _tokens()
    for _, swatches in COLOURS:
        for s in swatches:
            assert tokens[s.token] == s.value, s.token
