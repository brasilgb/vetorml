"""Accept commercial outcome feedback from the consuming application."""

from alembic import op

revision = "0008_commercial_feedback"
down_revision = "0007_knowledge_source_version"
branch_labels = None
depends_on = None

BASE_SIGNALS = ("folder_spam", "folder_not_spam", "folder_deleted", "folder_restored")


def change_signals(signals: tuple[str, ...]) -> None:
    allowed = ", ".join(f"'{signal}'" for signal in signals)
    op.execute("ALTER TABLE vetorml.decision_feedback DROP CONSTRAINT decision_feedback_signal_check")
    op.execute(
        "ALTER TABLE vetorml.decision_feedback ADD CONSTRAINT decision_feedback_signal_check "
        f"CHECK (signal IN ({allowed})) NOT VALID"
    )
    op.execute("ALTER TABLE vetorml.decision_feedback VALIDATE CONSTRAINT decision_feedback_signal_check")


def upgrade() -> None:
    change_signals((*BASE_SIGNALS, "commercial_won"))


def downgrade() -> None:
    # Keep feedback already recorded while restoring the former rule for new rows.
    allowed = ", ".join(f"'{signal}'" for signal in BASE_SIGNALS)
    op.execute("ALTER TABLE vetorml.decision_feedback DROP CONSTRAINT decision_feedback_signal_check")
    op.execute(
        "ALTER TABLE vetorml.decision_feedback ADD CONSTRAINT decision_feedback_signal_check "
        f"CHECK (signal IN ({allowed})) NOT VALID"
    )
