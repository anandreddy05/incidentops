
"""add incident fingerprint and event link

Revision ID: 24987b33953b
Revises: 46038c7eca8d
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "24987b33953b"
down_revision: Union[str, Sequence[str], None] = "46038c7eca8d"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "incidents",
        sa.Column("fingerprint", sa.String(length=64), nullable=True),
    )

    op.add_column(
        "telemetry_events",
        sa.Column("incident_id", sa.UUID(), nullable=True),
    )

    op.create_foreign_key(
        "fk_telemetry_events_incident_id",
        "telemetry_events",
        "incidents",
        ["incident_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.create_index(
        "ix_incidents_fingerprint",
        "incidents",
        ["fingerprint"],
    )


def downgrade() -> None:
    op.drop_index("ix_incidents_fingerprint", table_name="incidents")
    op.drop_constraint(
        "fk_telemetry_events_incident_id",
        "telemetry_events",
        type_="foreignkey",
    )
    op.drop_column("telemetry_events", "incident_id")
    op.drop_column("incidents", "fingerprint")
