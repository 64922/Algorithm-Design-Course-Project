from __future__ import annotations


class KnowledgeError(Exception):
    """知识库领域错误基类。"""


class KnowledgeNotFound(KnowledgeError):
    """文档或指定版本不存在。"""


class KnowledgeImportError(KnowledgeError):
    """知识清单整体不可读取或不合法。"""


class KnowledgeValidationError(KnowledgeError):
    """单篇知识文档内容校验失败。"""
