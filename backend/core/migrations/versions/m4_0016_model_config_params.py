"""M4-43 模型能力规格：model_config.params_json。

背景：不同能力的模型参数字段并不相同——对话模型用 max_tokens/temperature，
OCR 需要 MinerU 解析版本（vlm/pipeline）、公式/表格开关与默认语言，重排需要
默认 top_n。原表没有位置存这些专属参数，前端只能塞一张通用表单。

本迁移只新增一列：
- params_json：能力专属参数（JSON 对象），由 capability_specs 按能力校验；
  历史行为 NULL（等价于「全部使用默认值」）。

不改任何既有列与数据；downgrade 只删该列。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "m4_0016_model_config_params"
down_revision = "m4_0015_clean_strategy"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "model_config",
        sa.Column("params_json", sa.JSON, nullable=True),
        schema="public",
    )


def downgrade() -> None:
    op.drop_column("model_config", "params_json", schema="public")
