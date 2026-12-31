"""Add resumes.extracted_text and resumes.resume_vector — lazy caches for matching

Revision ID: 202609100001
Revises: 202608040003
Create Date: 2026-09-10 00:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "202609100001"
down_revision: Union[str, None] = "202608040003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("resumes", sa.Column("extracted_text", sa.Text(), nullable=True))
    op.add_column("resumes", sa.Column("resume_vector", sa.LargeBinary(), nullable=True))


def downgrade() -> None:
    op.drop_column("resumes", "resume_vector")
    op.drop_column("resumes", "extracted_text")
