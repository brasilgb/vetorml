"""Metadados de supervisão e normalização de feedback."""
from alembic import op

revision = "0005_supervised_feedback"
down_revision = "0004_decisions"


def upgrade() -> None:
    op.execute("""
        ALTER TABLE vetorml.classification_results ADD COLUMN supervised_version text;
        ALTER TABLE vetorml.classification_feedback
            ADD COLUMN decision_trace_id uuid,
            ADD COLUMN corrected_primary text,
            ADD COLUMN corrected_secondary text[] NOT NULL DEFAULT '{}',
            ADD COLUMN expected_outcome text CHECK (length(expected_outcome) <= 500),
            ADD COLUMN source text NOT NULL DEFAULT 'legacy' CHECK (source IN ('legacy', 'authenticated_api', 'curator')),
            ADD COLUMN source_reliability text NOT NULL DEFAULT 'unverified'
                CHECK (source_reliability IN ('unverified','verified')),
            ADD CONSTRAINT ck_feedback_secondary_count CHECK (cardinality(corrected_secondary) <= 4),
            ADD CONSTRAINT fk_feedback_decision_scope FOREIGN KEY (application_slug, tenant_id, decision_trace_id)
                REFERENCES vetorml.decisions(application_slug, tenant_id, trace_id),
            DROP CONSTRAINT classification_feedback_status_check,
            ADD CONSTRAINT classification_feedback_status_check
                CHECK (status IN ('pending','approved','rejected','incorporated'));
        UPDATE vetorml.classification_feedback SET
            corrected_primary = correct_intents[1], corrected_secondary = correct_intents[2:5]
        WHERE cardinality(correct_intents) > 0;
    """)


def downgrade() -> None:
    op.execute("""
        UPDATE vetorml.classification_feedback SET status = 'approved' WHERE status = 'incorporated';
        ALTER TABLE vetorml.classification_feedback
            DROP CONSTRAINT classification_feedback_status_check,
            ADD CONSTRAINT classification_feedback_status_check CHECK (status IN ('pending','approved','rejected')),
            DROP CONSTRAINT fk_feedback_decision_scope,
            DROP CONSTRAINT ck_feedback_secondary_count,
            DROP COLUMN source_reliability, DROP COLUMN source, DROP COLUMN expected_outcome,
            DROP COLUMN corrected_secondary, DROP COLUMN corrected_primary, DROP COLUMN decision_trace_id;
        ALTER TABLE vetorml.classification_results DROP COLUMN supervised_version;
    """)
