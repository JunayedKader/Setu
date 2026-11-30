"""Postgres sequence behind order numbers SETU-YYYY-NNNNNN (ORD-4).

One continuous sequence that never resets (owner decision 2026-11-30). nextval() is safe under
concurrency; numbers used by rolled-back transactions leave gaps, which is acceptable.
"""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("orders", "0001_initial"),
    ]

    operations = [
        migrations.RunSQL(
            sql="CREATE SEQUENCE orders_order_number_seq START 1",
            reverse_sql="DROP SEQUENCE orders_order_number_seq",
        ),
    ]
