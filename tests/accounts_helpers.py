"""Small helpers shared by the accounts tests."""

import re

from django.core import mail

STRONG_PASSWORD = "correct-horse-battery-staple"


def last_link() -> str:
    """The path of the last http(s) link in the most recent email (scheme and host dropped)."""
    assert mail.outbox, "no email was sent"
    urls = re.findall(r"https?://[^/\s]+(/\S*)", str(mail.outbox[-1].body))
    assert urls, "the email has no link"
    return str(urls[-1])
