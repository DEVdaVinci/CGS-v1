"""Index present modifier revisions without changing their authored history."""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("worlds", "0078_world_title_revision")]

    operations = [
        migrations.AddField(
            model_name="wikipropertymodifier",
            name="is_current_revision",
            field=models.BooleanField(db_default=True, editable=False),
        ),
        migrations.RunSQL(
            """
            UPDATE public.worlds_wikipropertymodifier AS previous
            SET is_current_revision = false
            FROM public.worlds_wikipropertymodifier AS successor
            WHERE successor.supersedes_id = previous.id;

            CREATE FUNCTION public.cgs_refresh_property_modifier_heads() RETURNS trigger
            LANGUAGE plpgsql SECURITY INVOKER AS $$
            DECLARE
                prior_predecessor uuid;
                next_predecessor uuid;
                next_revision uuid;
            BEGIN
                IF TG_OP <> 'INSERT' THEN
                    prior_predecessor := OLD.supersedes_id;
                END IF;
                IF TG_OP <> 'DELETE' THEN
                    next_predecessor := NEW.supersedes_id;
                    next_revision := NEW.id;
                END IF;

                WITH affected AS (
                    SELECT revision.id, NOT EXISTS (
                        SELECT 1 FROM public.worlds_wikipropertymodifier AS successor
                        WHERE successor.supersedes_id = revision.id
                    ) AS is_current
                    FROM public.worlds_wikipropertymodifier AS revision
                    WHERE revision.id IN (prior_predecessor, next_predecessor, next_revision)
                )
                UPDATE public.worlds_wikipropertymodifier AS revision
                SET is_current_revision = affected.is_current
                FROM affected
                WHERE revision.id = affected.id
                    AND revision.is_current_revision IS DISTINCT FROM affected.is_current;
                RETURN NULL;
            END
            $$;

            CREATE TRIGGER cgs_property_modifier_heads
                AFTER INSERT OR UPDATE OF supersedes_id OR DELETE
                ON public.worlds_wikipropertymodifier FOR EACH ROW
                EXECUTE FUNCTION public.cgs_refresh_property_modifier_heads();
            """,
            """
            DROP TRIGGER cgs_property_modifier_heads ON public.worlds_wikipropertymodifier;
            DROP FUNCTION public.cgs_refresh_property_modifier_heads();
            """,
        ),
        migrations.AddIndex(
            model_name="wikipropertymodifier",
            index=models.Index(fields=["subject", "property", "from_tick", "position", "id"],
                condition=models.Q(is_current_revision=True), name="wiki_property_modifier_current"),
        ),
    ]
