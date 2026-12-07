"""engines/evidence：证据引擎（快照/指纹/回放两模式/归档回读）。

接口协议：backend.shared.interfaces.EvidenceEngineProtocol（详设 02 §6）。禁止 import business.*（依赖白名单 01 §2）。
"""

from backend.core.engines.evidence.engine import *  # noqa: F401,F403
