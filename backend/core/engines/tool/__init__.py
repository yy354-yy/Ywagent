"""engines/tool：工具引擎（ToolRegistry/ToolExecutor/工具协议）。

接口协议：backend.shared.interfaces.ToolEngineProtocol（详设 02 §3）。禁止 import business.*（依赖白名单 01 §2）。
"""

from backend.core.engines.tool.engine import *  # noqa: F401,F403
