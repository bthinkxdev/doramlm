"""A plan version's money rules cannot change once it leaves draft or testing."""

from django.db import migrations

from core.db import PostgresSQL

FORWARD = """
CREATE OR REPLACE FUNCTION compensation_guard_rules() RETURNS trigger AS $$
DECLARE
    target bigint;
    state text;
BEGIN
    IF TG_OP = 'DELETE' THEN target := OLD.version_id; ELSE target := NEW.version_id; END IF;
    SELECT status INTO state FROM compensation_planversion WHERE id = target;
    IF state IS NOT NULL AND state NOT IN ('draft', 'testing') THEN
        RAISE EXCEPTION 'Rules of plan version % are locked (status %)', target, state
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF TG_OP = 'UPDATE' AND OLD.version_id <> NEW.version_id THEN
        RAISE EXCEPTION 'Rules cannot move between versions'
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION compensation_guard_version() RETURNS trigger AS $$
DECLARE
    lifecycle text[] := ARRAY['status', 'effective_from', 'effective_to', 'notes', 'updated_at',
                              'legal_approval_reference', 'approved_by_id', 'approved_at', 'activated_at'];
BEGIN
    IF OLD.status NOT IN ('draft', 'testing') THEN
        IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'Plan version % cannot be deleted', OLD.id
                USING ERRCODE = 'integrity_constraint_violation';
        END IF;
        IF (to_jsonb(NEW) - lifecycle) IS DISTINCT FROM (to_jsonb(OLD) - lifecycle) THEN
            RAISE EXCEPTION 'Terms of plan version % are locked (status %)', OLD.id, OLD.status
                USING ERRCODE = 'integrity_constraint_violation';
        END IF;
    END IF;
    IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER referral_rule_locked BEFORE INSERT OR UPDATE OR DELETE ON compensation_referralrule
    FOR EACH ROW EXECUTE FUNCTION compensation_guard_rules();
CREATE TRIGGER row_rule_locked BEFORE INSERT OR UPDATE OR DELETE ON compensation_rowrule
    FOR EACH ROW EXECUTE FUNCTION compensation_guard_rules();
CREATE TRIGGER plan_version_locked BEFORE UPDATE OR DELETE ON compensation_planversion
    FOR EACH ROW EXECUTE FUNCTION compensation_guard_version();
"""

BACKWARD = """
DROP TRIGGER IF EXISTS referral_rule_locked ON compensation_referralrule;
DROP TRIGGER IF EXISTS row_rule_locked ON compensation_rowrule;
DROP TRIGGER IF EXISTS plan_version_locked ON compensation_planversion;
DROP FUNCTION IF EXISTS compensation_guard_rules();
DROP FUNCTION IF EXISTS compensation_guard_version();
"""


class Migration(migrations.Migration):
    dependencies = [("compensation", "0003_append_only")]
    operations = [PostgresSQL(FORWARD, BACKWARD)]
