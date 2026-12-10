"""Index ml_prediction_logs for the click-to-prediction fraud join.

The Dashboard (and, from the next phase, Analytics) excludes fraud-flagged clicks by joining
click_events to ml_prediction_logs on timestamp, user, ad and campaign. Without a supporting
index that EXISTS lookup scans the whole table for every click. fraud_probability is included so
the check can be answered from the index alone.
"""

from typing import Sequence, Union

from alembic import op


revision: str = "20261107_pred_log_idx"
down_revision: Union[str, Sequence[str], None] = "20261019_auth_users"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

INDEX_NAME = "ix_ml_prediction_logs_click_join"


def upgrade() -> None:
    op.create_index(
        INDEX_NAME,
        "ml_prediction_logs",
        ["timestamp", "user_id", "ad_id", "campaign_id"],
        postgresql_include=["fraud_probability"],
        if_not_exists=True,
    )


def downgrade() -> None:
    op.drop_index(INDEX_NAME, table_name="ml_prediction_logs", if_exists=True)