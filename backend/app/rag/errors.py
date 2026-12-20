from __future__ import annotations


class KnowledgeError(Exception):
    """知识库领域错误基类。"""


class KnowledgeNotFound(KnowledgeError):
    """文档或指定版本不存在。"""


class KnowledgeImportError(KnowledgeError):
    """知识清单整体不可读取或不合法。"""


class KnowledgeValidationError(KnowledgeError):
    """单篇知识文档内容校验失败。"""


class KnowledgeIndexError(KnowledgeError):
    """检索索引错误基类（消息仅用于脱敏提示，不携带内部路径）。"""


class KnowledgeIndexUnavailable(KnowledgeIndexError):
    """索引尚未构建或不存在。"""


class KnowledgeIndexInvalid(KnowledgeIndexError):
    """索引文件损坏、校验失败或与正文/关键词/向量不一致。"""


class KnowledgeIndexBuildError(KnowledgeIndexError):
    """索引构建失败；旧版索引保持不变。"""
