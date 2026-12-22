from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001_sessions"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create the session table."""
    op.create_table(
        "sessions",
        sa.Column("key", sa.LargeBinary(length=32), primary_key=True),
        sa.Column("site", sa.String(length=64), nullable=False),
        sa.Column("subject", sa.String(length=255), nullable=False),
        sa.Column("keycloak_session", sa.String(length=255), nullable=False),
        sa.Column("tokens", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_sessions_site_keycloak_session", "sessions", ["site", "keycloak_session"])
    op.create_index("ix_sessions_site_subject", "sessions", ["site", "subject"])
    op.create_index("ix_sessions_expires_at", "sessions", ["expires_at"])


def downgrade() -> None:
    """Remove the session table."""
    op.drop_table("sessions")
