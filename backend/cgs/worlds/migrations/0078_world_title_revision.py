from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("worlds", "0077_world_access_wiki_write_epoch")]

    operations = [
        migrations.AddField(
            model_name="world",
            name="title_revision",
            field=models.PositiveBigIntegerField(db_default=0),
        ),
        migrations.RunSQL(
            """
            UPDATE world AS target
            SET title_revision = receipts.latest_revision
            FROM (
                SELECT world_id, max((result ->> 'title_revision')::bigint) AS latest_revision
                FROM mutation_receipt
                WHERE operation = 'rename_world' AND response_status = 200
                    AND jsonb_typeof(result -> 'title_revision') = 'number'
                GROUP BY world_id
            ) AS receipts
            WHERE target.id = receipts.world_id
            """,
            reverse_sql=migrations.RunSQL.noop,
        ),
    ]
