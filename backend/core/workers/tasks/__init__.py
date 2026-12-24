"""任务实现注册（一任务类型一文件，04 各状态机动作随业务工卡落地）。"""

from backend.core.workers.tasks.absence_tasks import absence_rule_evaluator  # noqa: F401  # M3-06
from backend.core.workers.tasks.alerts import delivery_rescan  # noqa: F401  # M1-AL delivery.rescan
from backend.core.workers.tasks.artifact_tasks import agent_artifact_purge  # noqa: F401  # M4 文件到期清理
from backend.core.workers.tasks.diagnosis import diagnosis_execute  # noqa: F401
from backend.core.workers.tasks.document import (  # noqa: F401  # M2-KN-02/04 q.document
    document_index_consistency,
    document_process,
    document_vector_purge,
)
from backend.core.workers.tasks.episode import (  # noqa: F401  # M1-AL-03/04 q.episode
    episode_merge,
    episode_no_recovery_scan,
    episode_recovery_confirm_scan,
)
from backend.core.workers.tasks.graph_tasks import graph_build_purge  # noqa: F401  # M3-03
from backend.core.workers.tasks.job_scans import pending_rescan, retry_due  # noqa: F401
from backend.core.workers.tasks.lease_recover import lease_recover  # noqa: F401
from backend.core.workers.tasks.metric import metric_aggregate, metric_collect  # noqa: F401  # M1-MT-03 q.metric
from backend.core.workers.tasks.outbox_tasks import (  # noqa: F401
    outbox_dispatch,
    outbox_dispatch_scan,
    outbox_sent_timeout,
)
from backend.core.workers.tasks.partition import partition_maintainer  # noqa: F401  # M1-MT-01 q.maintenance
from backend.core.workers.tasks.probe_tasks import probe_offline_scan  # noqa: F401  # M1-AL-07 q.maintenance
from backend.core.workers.tasks.risk_tasks import (  # noqa: F401  # M4-05 q.risk
    risk_forecast,
    risk_missed_scan,
)
