"""通知域（M4-55）：规则命中后的外部通知。

平台不再下发工单；规则动作 `notify` 通过 outbox(purpose=NOTIFY) 投递到
管理员配置的 Webhook 渠道（HTTP POST JSON），投递结果留在 outbox 可对账。
"""

from backend.core.modules.notification.models import NotifyChannel
from backend.core.modules.notification.service import NotificationService

__all__ = ["NotifyChannel", "NotificationService"]
