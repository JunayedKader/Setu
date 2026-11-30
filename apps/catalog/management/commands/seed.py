"""`python manage.py seed` (`make seed`): demo data. Safe to run repeatedly."""

from typing import Any

from django.core.management.base import BaseCommand

from apps.catalog import services


class Command(BaseCommand):
    help = "Load demo data: one category, one product, one variant with stock."

    def handle(self, *args: Any, **options: Any) -> None:
        result = services.seed_demo_catalog()
        if result.created:
            self.stdout.write(self.style.SUCCESS("Seeded the demo catalog."))
        else:
            self.stdout.write("Demo catalog already present; nothing changed.")
