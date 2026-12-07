"""engines/retrieval：检索引擎（双路召回/RRF/Rerank/权限前置/精确匹配通道）。

接口协议：backend.shared.interfaces.RetrievalEngineProtocol（详设 02 §4）。禁止 import business.*（依赖白名单 01 §2）。
"""

from backend.core.engines.retrieval.engine import *  # noqa: F401,F403
