"""Preserve authored Unit declarations independently of live Wiki assertions."""
import uuid

import django.db.models.deletion
from django.db import migrations, models
from django.db.models.functions import Now


CARRIERS = ("WikiAssertion", "WikiClaim", "WikiObservation", "WikiProposition", "WikiSignalCapture")


def retain_unit_history(apps, schema_editor):
    database = schema_editor.connection.alias
    revision = apps.get_model("worlds", "WikiUnitDeclarationRevision")
    conversion = apps.get_model("worlds", "WikiUnitConversionRevision")
    if (revision.objects.using(database).filter(source_edit__isnull=False).exists()
        or conversion.objects.using(database).exists()
        or any(apps.get_model("worlds", name).objects.using(database).filter(unit_version__isnull=False).exists()
               for name in CARRIERS)
    ):
        raise RuntimeError("Unit declaration versions and measurement pins require a compatible reader. Retain migration 0082.")


INTRINSIC_ARCHIVE = "wiki_unit_intrinsic_archive_v1"


def archive_intrinsic_units(apps, schema_editor):
    database = schema_editor.connection.alias
    carriers = [apps.get_model("worlds", name) for name in CARRIERS]
    carriers = [model for model in carriers if model.objects.using(database).filter(unit_is_intrinsic=True).exists()]
    if not carriers:
        return
    archive = schema_editor.quote_name(INTRINSIC_ARCHIVE)
    schema_editor.execute(f"""CREATE TABLE IF NOT EXISTS {archive} (
        carrier text NOT NULL, identity uuid NOT NULL, fingerprint bytea NOT NULL,
        PRIMARY KEY (carrier, identity, fingerprint))""")
    for model in carriers:
        table = schema_editor.quote_name(model._meta.db_table)
        schema_editor.execute(f"""
            INSERT INTO {archive} (carrier, identity, fingerprint)
            SELECT %s, intrinsic_carrier.id,
                sha256(convert_to((to_jsonb(intrinsic_carrier) - 'unit_is_intrinsic' - 'unit_version_id')::text, 'UTF8'))
            FROM {table} AS intrinsic_carrier WHERE intrinsic_carrier.unit_is_intrinsic
            ON CONFLICT DO NOTHING
        """, [model._meta.db_table])


def restore_intrinsic_units(apps, schema_editor):
    if INTRINSIC_ARCHIVE not in schema_editor.connection.introspection.table_names():
        return
    archive = schema_editor.quote_name(INTRINSIC_ARCHIVE)
    for name in CARRIERS:
        model = apps.get_model("worlds", name)
        table = schema_editor.quote_name(model._meta.db_table)
        schema_editor.execute(f"""
            WITH restored AS (
                UPDATE {table} AS intrinsic_carrier SET unit_is_intrinsic = true
                FROM {archive} AS stored
                WHERE stored.carrier = %s AND stored.identity = intrinsic_carrier.id
                    AND stored.fingerprint = sha256(convert_to(
                        (to_jsonb(intrinsic_carrier) - 'unit_is_intrinsic' - 'unit_version_id')::text, 'UTF8'))
                RETURNING intrinsic_carrier.id, stored.fingerprint
            )
            DELETE FROM {archive} AS stored USING restored
            WHERE stored.carrier = %s AND stored.identity = restored.id AND stored.fingerprint = restored.fingerprint
        """, [model._meta.db_table, model._meta.db_table])
    # A row changed by an older writer does not acquire an earlier capture's
    # marker. Keep the unmatched records for an explicit factual review.
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(f"SELECT EXISTS (SELECT 1 FROM {archive})")
        remains = cursor.fetchone()[0]
    if not remains:
        schema_editor.execute(f"DROP TABLE {archive}")


class Migration(migrations.Migration):
    dependencies = [("worlds", "0081_occurrence_point_facts")]

    operations = [
        migrations.CreateModel(
            name="WikiUnitDeclarationRevision",
            fields=[
                ("created_at", models.DateTimeField(db_default=Now())),
                ("id", models.UUIDField(editable=False, primary_key=True, serialize=False)),
                ("revision", models.PositiveIntegerField()),
                ("source_edit", models.PositiveBigIntegerField(null=True)),
                ("label", models.CharField(max_length=500)),
                ("author_only", models.BooleanField()),
                ("snapshot", models.JSONField()),
                ("declaration", models.ForeignKey(
                    on_delete=django.db.models.deletion.RESTRICT, related_name="unit_revisions", to="worlds.wikiassertion")),
            ],
            options={"constraints": [
                models.UniqueConstraint(fields=("declaration", "revision"), name="wiki_unit_declaration_revision"),
                models.CheckConstraint(condition=models.Q(revision__gt=0), name="wiki_unit_positive_revision"),
            ]},
        ),
        migrations.CreateModel(
            name="WikiUnitConversionRevision",
            fields=[
                ("created_at", models.DateTimeField(db_default=Now())),
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("conversion_id", models.UUIDField(default=uuid.uuid4, editable=False)),
                ("source_edit", models.PositiveBigIntegerField()),
                ("effective", models.JSONField()),
                ("context", models.JSONField(default=list)),
                ("numerator", models.DecimalField(decimal_places=0, max_digits=50)),
                ("denominator", models.DecimalField(decimal_places=0, max_digits=50)),
                ("from_unit", models.ForeignKey(on_delete=django.db.models.deletion.RESTRICT,
                    related_name="+", to="worlds.wikiunitdeclarationrevision")),
                ("to_unit", models.ForeignKey(on_delete=django.db.models.deletion.RESTRICT,
                    related_name="+", to="worlds.wikiunitdeclarationrevision")),
                ("source", models.ForeignKey(on_delete=django.db.models.deletion.RESTRICT,
                    related_name="+", to="worlds.wikientry")),
                ("supersedes", models.OneToOneField(on_delete=django.db.models.deletion.RESTRICT,
                    null=True, related_name="successor", to="worlds.wikiunitconversionrevision")),
            ],
            options={
                "indexes": [models.Index(fields=["from_unit", "to_unit", "-source_edit"],
                    name="wiki_unit_conversion_pair")],
                "constraints": [
                    models.CheckConstraint(condition=models.Q(numerator__gt=0, denominator__gt=0),
                        name="wiki_unit_positive_rate"),
                    models.CheckConstraint(condition=~models.Q(from_unit=models.F("to_unit")),
                        name="wiki_unit_conversion_distinct"),
                ],
            },
        ),
        *(
            migrations.AddField(
                model_name=name.lower(), name="unit_version",
                field=models.ForeignKey(
                    null=True, on_delete=django.db.models.deletion.RESTRICT, related_name="+",
                    to="worlds.wikiunitdeclarationrevision"),
            )
            for name in CARRIERS
        ),
        *(
            migrations.AddField(
                model_name=name.lower(), name="unit_is_intrinsic",
                field=models.BooleanField(default=False, db_default=False),
            )
            for name in CARRIERS
        ),
        migrations.RunSQL(
            """
            CREATE FUNCTION public.cgs_wiki_unit_payload(input_row public.worlds_wikiassertion) RETURNS jsonb
            LANGUAGE sql IMMUTABLE SECURITY INVOKER AS $$
                SELECT jsonb_build_object('from_tick', input_row.from_tick, 'until_tick', input_row.until_tick,
                    'source', input_row.source, 'citation_id', input_row.citation_id,
                    'opened_by_id', input_row.opened_by_id, 'closed_by_id', input_row.closed_by_id)
            $$;

            -- Migration-time observation of the visible declaration. Earlier
            -- measurements do not acquire a new pin from this observation.
            INSERT INTO public.worlds_wikiunitdeclarationrevision
                (id, declaration_id, revision, source_edit, label, author_only, snapshot)
            SELECT md5(assertion.id::text || ':unit:1')::uuid, assertion.id, 1, NULL,
                assertion.value #>> '{}', assertion.author_only, public.cgs_wiki_unit_payload(assertion)
            FROM public.worlds_wikiassertion AS assertion
            WHERE assertion.field = 'unit' AND jsonb_typeof(assertion.value) = 'string'
                AND length(assertion.value #>> '{}') BETWEEN 1 AND 500;

            CREATE FUNCTION public.cgs_append_wiki_unit_revision() RETURNS trigger
            LANGUAGE plpgsql SECURITY INVOKER AS $$
            DECLARE
                declaration_snapshot jsonb := public.cgs_wiki_unit_payload(NEW);
                next_revision integer;
                accepted_edit bigint;
            BEGIN
                IF jsonb_typeof(NEW.value) <> 'string' OR length(NEW.value #>> '{}') NOT BETWEEN 1 AND 500 THEN
                    RETURN NULL;
                END IF;
                IF TG_OP = 'UPDATE' THEN
                    IF NEW.value IS NOT DISTINCT FROM OLD.value AND NEW.author_only = OLD.author_only
                        AND declaration_snapshot = public.cgs_wiki_unit_payload(OLD) THEN
                        RETURN NULL;
                    END IF;
                END IF;

                SELECT coalesce(max(revision), 0) + 1 INTO next_revision
                FROM public.worlds_wikiunitdeclarationrevision WHERE declaration_id = NEW.id;
                SELECT wiki.edit_counter + 1 INTO STRICT accepted_edit
                FROM public.worlds_wikiworld AS wiki
                JOIN public.worlds_wikientry AS entry ON entry.wiki_id = wiki.world_id
                WHERE entry.id = NEW.entry_id;

                INSERT INTO public.worlds_wikiunitdeclarationrevision
                    (id, declaration_id, revision, source_edit, label, author_only, snapshot)
                VALUES (md5(NEW.id::text || ':unit:' || next_revision::text)::uuid,
                    NEW.id, next_revision, accepted_edit, NEW.value #>> '{}', NEW.author_only, declaration_snapshot);
                RETURN NULL;
            END
            $$;

            CREATE TRIGGER cgs_wiki_unit_revision
                AFTER INSERT OR UPDATE ON public.worlds_wikiassertion FOR EACH ROW
                WHEN (NEW.field = 'unit')
                EXECUTE FUNCTION public.cgs_append_wiki_unit_revision();
            """,
            """
            DROP TRIGGER cgs_wiki_unit_revision ON public.worlds_wikiassertion;
            DROP FUNCTION public.cgs_append_wiki_unit_revision();
            DROP FUNCTION public.cgs_wiki_unit_payload(public.worlds_wikiassertion);
            """,
        ),
        migrations.RunPython(restore_intrinsic_units, archive_intrinsic_units),
        migrations.RunPython(migrations.RunPython.noop, retain_unit_history),
    ]
