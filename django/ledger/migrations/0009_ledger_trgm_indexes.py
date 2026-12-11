from django.db import migrations


TRGM_INDEXES = (
    ("idx_ledger_lrno_trgm", "l_r_no"),
    ("idx_ledger_item_trgm", "item"),
    ("idx_ledger_supplier_trgm", "supplier"),
    ("idx_ledger_transport_trgm", "transport"),
    ("idx_ledger_location_trgm", "location"),
)


def create_trgm_indexes(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm;")
        for idx_name, col in TRGM_INDEXES:
            cursor.execute(
                f"CREATE INDEX IF NOT EXISTS {idx_name} "
                f"ON ledger_ledgerdata USING gin ({col} gin_trgm_ops);"
            )


def drop_trgm_indexes(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        for idx_name, _ in TRGM_INDEXES:
            cursor.execute(f"DROP INDEX IF EXISTS {idx_name};")


class Migration(migrations.Migration):

    dependencies = [
        ("ledger", "0008_alter_ledgerdata_unique_together"),
    ]

    operations = [
        migrations.RunPython(create_trgm_indexes, reverse_code=drop_trgm_indexes),
    ]
