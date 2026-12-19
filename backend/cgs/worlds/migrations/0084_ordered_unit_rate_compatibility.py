from django.db import migrations
from django.db.migrations.exceptions import IrreversibleError
from django.db.models import Q


def preserve_ordered_unit_rates(apps, schema_editor):
    rate = apps.get_model("worlds", "WikiUnitConversionRevision")
    ordered = Q(effective__from__kind="event_step") | Q(effective__until__kind="event_step")
    if rate.objects.using(schema_editor.connection.alias).filter(ordered).exists():
        raise IrreversibleError("The database contains rates with named occurrence positions. Preserve them with the compatible schema.")


class Migration(migrations.Migration):
    dependencies = [("worlds", "0083_unit_conversion_knowledge")]
    operations = [migrations.RunPython(migrations.RunPython.noop, preserve_ordered_unit_rates)]
