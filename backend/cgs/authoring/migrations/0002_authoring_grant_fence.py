from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("authoring", "0001_initial")]
    operations = [
        migrations.RunSQL(
            """
            CREATE FUNCTION cgs_authoring_grant_epoch() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                IF TG_OP = 'UPDATE' AND
                    OLD.enabled IS NOT DISTINCT FROM NEW.enabled AND
                    OLD.role IS NOT DISTINCT FROM NEW.role AND
                    OLD.capabilities IS NOT DISTINCT FROM NEW.capabilities THEN
                    RETURN NEW;
                END IF;
                IF TG_OP = 'DELETE' THEN
                    INSERT INTO authoring_authoringgrantepoch(world_id, principal_id, epoch)
                    VALUES(OLD.world_id, OLD.account_id, gen_random_uuid())
                    ON CONFLICT(world_id, principal_id) DO UPDATE SET epoch=EXCLUDED.epoch;
                    RETURN OLD;
                END IF;
                INSERT INTO authoring_authoringgrantepoch(world_id, principal_id, epoch)
                VALUES(NEW.world_id, NEW.account_id, gen_random_uuid())
                ON CONFLICT(world_id, principal_id) DO UPDATE SET epoch=EXCLUDED.epoch;
                RETURN NEW;
            END $$;
            CREATE TRIGGER cgs_authoring_grant_epoch
                AFTER INSERT OR UPDATE OR DELETE ON world_access FOR EACH ROW
                EXECUTE FUNCTION cgs_authoring_grant_epoch();
            """,
            """
            DROP TRIGGER cgs_authoring_grant_epoch ON world_access;
            DROP FUNCTION cgs_authoring_grant_epoch();
            """,
        ),
    ]
