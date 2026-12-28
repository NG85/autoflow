"""archive_local_contacts_table

Revision ID: e5cfe45daa02
Revises: 61e4ef00998d
Create Date: 2026-12-22 10:00:00.000000

"""

from alembic import op


revision = "e5cfe45daa02"
down_revision = "61e4ef00998d"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.rename_table("local_contacts", "local_contacts_archive")


def downgrade() -> None:
    op.rename_table("local_contacts_archive", "local_contacts")
