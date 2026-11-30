"""PostgreSQL refuses to commit a journal entry whose debits and credits differ."""

from django.db import migrations

from core.db import PostgresSQL

FORWARD = """
CREATE OR REPLACE FUNCTION ledger_check_balanced() RETURNS trigger AS $$
DECLARE
    target bigint;
    debit numeric;
    credit numeric;
    header bigint;
BEGIN
    IF TG_TABLE_NAME = 'ledger_journalline' THEN target := NEW.entry_id; ELSE target := NEW.id; END IF;
    SELECT COALESCE(SUM(amount_paise) FILTER (WHERE direction = 'D'), 0),
           COALESCE(SUM(amount_paise) FILTER (WHERE direction = 'C'), 0)
      INTO debit, credit
      FROM ledger_journalline WHERE entry_id = target;
    SELECT amount_paise INTO header FROM ledger_journalentry WHERE id = target;
    IF debit <> credit OR debit <> header THEN
        RAISE EXCEPTION 'Journal entry % does not balance (debit %, credit %, amount %)',
            target, debit, credit, header
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;

CREATE CONSTRAINT TRIGGER journal_line_balanced AFTER INSERT ON ledger_journalline
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION ledger_check_balanced();
CREATE CONSTRAINT TRIGGER journal_entry_balanced AFTER INSERT ON ledger_journalentry
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION ledger_check_balanced();
"""

BACKWARD = """
DROP TRIGGER IF EXISTS journal_line_balanced ON ledger_journalline;
DROP TRIGGER IF EXISTS journal_entry_balanced ON ledger_journalentry;
DROP FUNCTION IF EXISTS ledger_check_balanced();
"""


class Migration(migrations.Migration):
    dependencies = [("ledger", "0002_append_only")]
    operations = [PostgresSQL(FORWARD, BACKWARD)]
