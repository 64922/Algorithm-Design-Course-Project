"""实验室只读用例的可预期错误。"""


class LaboratoryConversationNotFound(Exception):
    """会话不存在。"""


class LaboratoryRunNotFound(Exception):
    """执行记录不存在或不属于指定会话。"""


__all__ = ["LaboratoryConversationNotFound", "LaboratoryRunNotFound"]
