"""`python manage.py seed` (`make seed`): demo data. Safe to run repeatedly."""

from typing import Any

from django.core.management.base import BaseCommand

from apps.catalog import services


class Command(BaseCommand):
    help = "Load demo data: the demo product plus ~50 products in 6 categories, with images."

    def handle(self, *args: Any, **options: Any) -> None:
        demo = services.seed_demo_catalog()
        created = services.seed_catalog()
        if demo.created or created:
            self.stdout.write(
                self.style.SUCCESS(
                    f"Seeded {created} catalog product(s); thumbnails are made by the worker."
                )
            )
        else:
            self.stdout.write("Demo catalog already present; nothing changed.")
