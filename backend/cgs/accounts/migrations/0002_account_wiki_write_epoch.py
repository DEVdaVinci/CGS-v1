from django.contrib.postgres.functions import RandomUUID
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("accounts", "0001_initial")]
    operations = [
        migrations.AddField(
            model_name="account",
            name="wiki_write_epoch",
            field=models.UUIDField(db_default=RandomUUID(), editable=False),
        ),
        migrations.RunSQL(
            """
            CREATE FUNCTION cgs_rotate_account_wiki_write_epoch() RETURNS trigger
            LANGUAGE plpgsql AS $$
            BEGIN
                NEW.wiki_write_epoch := CASE
                    WHEN OLD.is_active AND NOT NEW.is_active THEN gen_random_uuid()
                    ELSE OLD.wiki_write_epoch
                END;
                RETURN NEW;
            END
            $$;
            CREATE TRIGGER cgs_account_wiki_write_epoch
                BEFORE UPDATE ON accounts_account FOR EACH ROW
                EXECUTE FUNCTION cgs_rotate_account_wiki_write_epoch();
            """,
            """
            DROP TRIGGER cgs_account_wiki_write_epoch ON accounts_account;
            DROP FUNCTION cgs_rotate_account_wiki_write_epoch();
            """,
        ),
    ]
