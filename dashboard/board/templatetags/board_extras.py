from datetime import datetime
from zoneinfo import ZoneInfo

from django import template
from django.conf import settings

register = template.Library()


@register.filter
def local(value):
    """UTC ISO string -> 'Dec 08 14:05' in the display timezone."""
    if not value:
        return "–"
    try:
        dt = datetime.fromisoformat(value)
        return dt.astimezone(ZoneInfo(settings.DISPLAY_TZ)).strftime("%b %d %H:%M")
    except (ValueError, TypeError):
        return str(value)[:16]


@register.filter
def num(value, digits=2):
    if value is None:
        return "–"
    return f"{value:,.{int(digits)}f}"


@register.filter
def signed(value, digits=2):
    if value is None:
        return "–"
    return f"{value:+,.{int(digits)}f}"


@register.filter
def tone(value):
    if value is None or value == 0:
        return ""
    return "pos" if value > 0 else "neg"


@register.filter
def pct(value):
    return "–" if value is None else f"{value:.0f}%"
