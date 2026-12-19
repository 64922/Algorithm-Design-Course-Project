"""铁路在线数据源验证模块（Issue #12 / W01）的组合门面。

实现拆分为 core（脱敏/解析/加载）、mappers（字段映射/错误分类）与
probes（预算/探测/已认证验证）。本文件保留原有公开接口，仅用标准库；
默认函数不访问网络，只有显式调用 probe_unauthenticated()/verify_live()
才会发出 HTTP 请求。
"""
from __future__ import annotations

try:
    from .core import *  # noqa: F401,F403
    from .mappers import *  # noqa: F401,F403
    from .mappers import _error  # noqa: F401
    from .probes import *  # noqa: F401,F403
    from .probes import LiveVerificationBlocked, _assert_no_secret_in_probe  # noqa: F401
except ImportError:  # 直接以 experiments/railway 为 sys.path 运行
    from core import *  # type: ignore # noqa: F401,F403
    from mappers import *  # type: ignore # noqa: F401,F403
    from mappers import _error  # type: ignore # noqa: F401
    from probes import *  # type: ignore # noqa: F401,F403
    from probes import LiveVerificationBlocked, _assert_no_secret_in_probe  # type: ignore # noqa: F401
