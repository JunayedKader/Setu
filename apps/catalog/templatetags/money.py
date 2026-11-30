"""`{% load money %}` → `{{ amount_paisa|taka }}` renders integer paisa as ৳1,250 (SPEC §4)."""

from django import template

register = template.Library()


@register.filter
def taka(paisa: int | str | None) -> str:
    if paisa is None or paisa == "":
        return ""
    try:
        value = int(paisa)
    except (TypeError, ValueError):
        return ""  # never break a page over a bad value
    sign = "-" if value < 0 else ""
    whole, fraction = divmod(abs(value), 100)
    if fraction:
        return f"{sign}৳{whole:,}.{fraction:02d}"
    return f"{sign}৳{whole:,}"
