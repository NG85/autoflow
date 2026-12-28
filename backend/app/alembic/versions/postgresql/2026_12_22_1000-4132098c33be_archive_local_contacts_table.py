"""archive local_contacts table

Revision ID: 4132098c33be
Revises: d0df16a1c756
Create Date: 2026-12-22 10:00:00.000000

"""

from alembic import op


revision = "4132098c33be"
down_revision = "d0df16a1c756"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.rename_table("local_contacts", "local_contacts_archive")


def downgrade() -> None:
    op.rename_table("local_contacts_archive", "local_contacts")
