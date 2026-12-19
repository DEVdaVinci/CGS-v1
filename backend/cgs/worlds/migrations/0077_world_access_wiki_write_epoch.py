from django.contrib.postgres.functions import RandomUUID
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0002_account_wiki_write_epoch"),
        ("worlds", "0076_wiki_map_image_disposal"),
    ]
    operations = [
        migrations.AddField(
            model_name="worldaccess",
            name="wiki_write_epoch",
            field=models.UUIDField(db_default=RandomUUID(), editable=False),
        ),
        migrations.RunSQL(
            """
            CREATE FUNCTION cgs_rotate_world_wiki_write_epoch() RETURNS trigger
            LANGUAGE plpgsql AS $$
            BEGIN
                NEW.wiki_write_epoch := CASE
                    WHEN OLD.enabled AND (OLD.role = 'owner' OR
                        (OLD.role = 'editor' AND OLD.capabilities ? 'edit_world'))
                    AND NOT (NEW.enabled AND (NEW.role = 'owner' OR
                        (NEW.role = 'editor' AND NEW.capabilities ? 'edit_world')))
                    THEN gen_random_uuid()
                    ELSE OLD.wiki_write_epoch
                END;
                RETURN NEW;
            END
            $$;
            CREATE TRIGGER cgs_world_wiki_write_epoch
                BEFORE UPDATE ON world_access FOR EACH ROW
                EXECUTE FUNCTION cgs_rotate_world_wiki_write_epoch();
            """,
            """
            DROP TRIGGER cgs_world_wiki_write_epoch ON world_access;
            DROP FUNCTION cgs_rotate_world_wiki_write_epoch();
            """,
        ),
    ]
