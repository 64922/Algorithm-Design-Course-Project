"""第二层业务语义标签与冻结监督标签常量。

业务意图与服务端持久化无关，仅表达“旅客想办理或咨询什么”，不等同于工具、
执行授权或第一层监督标签。第一层监督标签保持 RiSAWOZ 冻结映射版本不变。
"""

from __future__ import annotations

from enum import StrEnum

INTENT_LABEL_VERSION = "risawoz-train-intent-v1"
BIO_LABEL_VERSION = "risawoz-train-bio-v1"
MODEL_ARTIFACT_SCHEMA_VERSION = "e1-model-artifact-v1"
SEMANTIC_SCHEMA_VERSION = "railmind-business-semantics-v1"

FROZEN_SUPERVISOR_INTENT_LABELS: tuple[str, ...] = (
    "INFORM_CONSTRAINT",
    "REQUEST_TRAIN",
    "REQUEST_PRICE",
    "REQUEST_DEPARTURE_TIME",
    "REQUEST_ARRIVAL_TIME",
    "REQUEST_DURATION",
    "GREETING",
    "GENERAL",
)

FROZEN_ENTITY_TYPES: tuple[str, ...] = (
    "DEPARTURE",
    "DESTINATION",
    "DATE",
    "TRAIN_TYPE",
    "SEAT_TYPE",
)

FROZEN_BIO_LABELS: tuple[str, ...] = ("O",) + tuple(
    f"{prefix}-{entity_type}"
    for entity_type in FROZEN_ENTITY_TYPES
    for prefix in ("B", "I")
)


class SupervisorIntentLabel(StrEnum):
    INFORM_CONSTRAINT = "INFORM_CONSTRAINT"
    REQUEST_TRAIN = "REQUEST_TRAIN"
    REQUEST_PRICE = "REQUEST_PRICE"
    REQUEST_DEPARTURE_TIME = "REQUEST_DEPARTURE_TIME"
    REQUEST_ARRIVAL_TIME = "REQUEST_ARRIVAL_TIME"
    REQUEST_DURATION = "REQUEST_DURATION"
    GREETING = "GREETING"
    GENERAL = "GENERAL"


class SupervisorEntityType(StrEnum):
    DEPARTURE = "DEPARTURE"
    DESTINATION = "DESTINATION"
    DATE = "DATE"
    TRAIN_TYPE = "TRAIN_TYPE"
    SEAT_TYPE = "SEAT_TYPE"


class BusinessIntent(StrEnum):
    SEARCH_TRAIN = "SEARCH_TRAIN"
    QUERY_TRAIN_DETAIL = "QUERY_TRAIN_DETAIL"
    PLAN_TRIP = "PLAN_TRIP"
    MODIFY_TRIP = "MODIFY_TRIP"
    COMPARE_OPTIONS = "COMPARE_OPTIONS"
    RECOMMEND_OPTION = "RECOMMEND_OPTION"
    SAVE_TRIP = "SAVE_TRIP"
    LIST_TRIPS = "LIST_TRIPS"
    LOAD_TRIP = "LOAD_TRIP"
    RENAME_TRIP = "RENAME_TRIP"
    COPY_TRIP = "COPY_TRIP"
    DELETE_TRIP = "DELETE_TRIP"
    BOOK_TICKET = "BOOK_TICKET"
    QUERY_ORDER = "QUERY_ORDER"
    CHANGE_TICKET = "CHANGE_TICKET"
    REFUND_TICKET = "REFUND_TICKET"
    ESTIMATE_FEE = "ESTIMATE_FEE"
    QUERY_POLICY = "QUERY_POLICY"
    CONFIRM = "CONFIRM"
    CANCEL = "CANCEL"
    RESUME_TASK = "RESUME_TASK"
    GENERAL_CHAT = "GENERAL_CHAT"
    OUT_OF_SCOPE = "OUT_OF_SCOPE"


BUSINESS_INTENT_DESCRIPTIONS: dict[BusinessIntent, str] = {
    BusinessIntent.SEARCH_TRAIN: "查询车次或票价等信息",
    BusinessIntent.QUERY_TRAIN_DETAIL: "查询指定车次详情",
    BusinessIntent.PLAN_TRIP: "制定行程",
    BusinessIntent.MODIFY_TRIP: "修改计划，不改变已出票订单",
    BusinessIntent.COMPARE_OPTIONS: "比较方案",
    BusinessIntent.RECOMMEND_OPTION: "推荐方案",
    BusinessIntent.SAVE_TRIP: "保存计划",
    BusinessIntent.LIST_TRIPS: "查询已保存计划",
    BusinessIntent.LOAD_TRIP: "查看已保存计划详情",
    BusinessIntent.RENAME_TRIP: "重命名计划",
    BusinessIntent.COPY_TRIP: "复制计划",
    BusinessIntent.DELETE_TRIP: "删除计划",
    BusinessIntent.BOOK_TICKET: "申请模拟购票",
    BusinessIntent.QUERY_ORDER: "查询订单",
    BusinessIntent.CHANGE_TICKET: "申请模拟改签",
    BusinessIntent.REFUND_TICKET: "申请模拟退票",
    BusinessIntent.ESTIMATE_FEE: "试算费用，不写订单",
    BusinessIntent.QUERY_POLICY: "铁路政策咨询",
    BusinessIntent.CONFIRM: "对当前待办表示确认，仍需后端校验",
    BusinessIntent.CANCEL: "取消当前待办，不等于退票",
    BusinessIntent.RESUME_TASK: "继续当前业务焦点",
    BusinessIntent.GENERAL_CHAT: "一般交流",
    BusinessIntent.OUT_OF_SCOPE: "超出铁路服务范围",
}

TRANSACTION_INTENTS: frozenset[BusinessIntent] = frozenset(
    {
        BusinessIntent.BOOK_TICKET,
        BusinessIntent.CHANGE_TICKET,
        BusinessIntent.REFUND_TICKET,
    }
)

# 允许 DeepSeek 辅助解释显式提出的字段；其它字段一律拒绝。
ASSIST_ALLOWED_FIELDS: tuple[str, ...] = (
    "origin",
    "destination",
    "departure_date",
    "return_date",
    "departure_after",
    "departure_before",
    "arrival_after",
    "arrival_before",
    "seat_type",
    "train_type",
    "passenger_count",
    "train_number",
    "policy_topic",
    "target_passenger",
    "target_segment",
    "fee_action",
)
