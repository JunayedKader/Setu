"""Field validators for this app's models.

Other apps don't import this module directly: they use the re-export in selectors.py
(module-boundary rule, CLAUDE.md).
"""

from django.core.validators import RegexValidator

# ACC-5: Bangladeshi mobile number, 11 digits starting with 01.
bd_phone = RegexValidator(r"^01\d{9}$", "Enter a Bangladeshi mobile number: 01XXXXXXXXX.")
