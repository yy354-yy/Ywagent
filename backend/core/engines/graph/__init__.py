"""engines/graph：图谱引擎（build_id 查询约束/版本指针/有参查询）。

接口协议：backend.shared.interfaces.GraphEngineProtocol（详设 02 §8）。禁止 import business.*（依赖白名单 01 §2）。
"""

from backend.core.engines.graph.engine import *  # noqa: F401,F403
