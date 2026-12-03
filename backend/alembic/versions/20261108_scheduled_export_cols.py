"""Store the recipient, format and weekday of scheduled analytics exports.

scheduled_reports only held a name and a frequency, so the e-mail address, file format and weekday
chosen in the Analytics export console had nowhere to live. The three new columns are nullable, so
existing rows (and the seed scripts) are unaffected.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "20261108_sched_export"
down_revision: Union[str, Sequence[str], None] = "20261107_pred_log_idx"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("scheduled_reports", sa.Column("recipient_email", sa.String(255), nullable=True))
    op.add_column("scheduled_reports", sa.Column("export_format", sa.String(16), nullable=True))
    op.add_column("scheduled_reports", sa.Column("day_of_week", sa.String(16), nullable=True))


def downgrade() -> None:
    op.drop_column("scheduled_reports", "day_of_week")
    op.drop_column("scheduled_reports", "export_format")
    op.drop_column("scheduled_reports", "recipient_email")