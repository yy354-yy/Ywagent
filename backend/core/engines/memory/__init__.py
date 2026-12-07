"""engines/memory：记忆引擎（三类记忆+候选快照 candidate_set）。

接口协议：backend.shared.interfaces.MemoryEngineProtocol（详设 02 §2）。禁止 import business.*（依赖白名单 01 §2）。
"""

from backend.core.engines.memory.engine import *  # noqa: F401,F403
