"""铁路知识问题补全规则：主题、主体、时间、否定与个案条件提取。"""

from __future__ import annotations

import re

_TOPIC_LABELS: dict[str, str] = {
    "STUDENT_TICKET": "学生优惠票",
    "REFUND": "退票",
    "CHANGE": "改签",
    "BAGGAGE": "行李与携带品",
    "ENTRY_EXIT": "进站与乘车",
    "TICKET_TYPES": "车票种类",
    "PROHIBITED": "禁限带物品",
    "GENERAL_POLICY": "铁路政策",
}

_TOPIC_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "STUDENT_TICKET",
        re.compile(
            r"学生优惠票|学生票|学生证|优惠区间|资质核验|毕业生|新生|优惠次数|"
            r"减价优待|学生优惠|每学年.{0,6}次"
        ),
    ),
    (
        "REFUND",
        re.compile(r"退票费|退票手续费|退票|退款|退吗|退呢|退不了|退了"),
    ),
    (
        "CHANGE",
        re.compile(r"改签费|改签|变更到站|换签|改到|改期"),
    ),
    (
        "BAGGAGE",
        re.compile(
            r"行李|携带品|随身携带|香烟|白酒|宠物|动物|自行车|折叠车|"
            r"充电宝|电池|超重|违章携带|托运"
        ),
    ),
    (
        "ENTRY_EXIT",
        re.compile(r"进站|出站|检票|实名制|实名验证|身份证"),
    ),
    (
        "TICKET_TYPES",
        re.compile(r"车票的种类|车票种类|联程车票|联程|通票|磁介质|电子客票|车票类型"),
    ),
    (
        "PROHIBITED",
        re.compile(r"违禁|禁带|禁止携带|限制携带|禁限带"),
    ),
)

_REFUND_AFTER_DEPARTURE_RE = re.compile(
    r"开车后|开车之后|已经开|已开|车开了|列车.{0,4}开了|错过.{0,4}车|没赶上|误车|迟到"
)
_ABNORMAL_REASONS: tuple[tuple[str, str], ...] = (
    ("运行中断", "运行中断"),
    ("铁路运输企业责任", "铁路运输企业责任"),
    ("自然灾害", "自然灾害"),
    ("晚点", "列车晚点"),
    ("停运", "列车停运"),
    ("地震", "地震"),
    ("洪水", "洪水"),
    ("台风", "台风"),
    ("暴雨", "暴雨"),
    ("故障", "设备故障"),
    ("事故", "事故"),
)
_ORDINARY_REASON_RE = re.compile(
    r"自己迟到|个人原因|自身原因|普通情况|普通情形|没赶上车|错过了车|误车|迟到|自行"
)
_NEGATION_PREFIX_RE = re.compile(
    r"(?:不是|并非|不属于|没有|非|不|未|无)(?:列车)?(?:因为|因|是|属于)?$"
)
_NEGATION_RE = re.compile(
    r"不办理|不得|不能|不可|不予|不收取|不收|无需|免收|禁止|无法|没有|未|不"
)
_TIME_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"开车前\s*\d+\s*(?:小时|天|日)\s*(?:（含）|\(含\))?\s*(?:以上|以内|内)?"),
    re.compile(r"开车前\s*(?:不足|不到|小于|超过|大于)\s*\d+\s*(?:小时|天|日)"),
    re.compile(r"不足\s*\d+\s*(?:小时|天|日)(?:以内|内)?"),
    re.compile(r"(?:提前|至少)\s*[零一二两三四五六七八九十\d]+\s*(?:天|日|小时)"),
    re.compile(r"\d+\s*(?:日|天)(?:以内|内)"),
    re.compile(r"每学年|当年|当年开学前"),
    re.compile(r"开车后|开车前|开车时间前|发站开车后"),
    re.compile(r"每学年.{0,12}(?:次|期限)"),
)
_SUBJECT_TERMS: tuple[str, ...] = (
    "学生优惠票",
    "学生票",
    "学生证",
    "毕业生",
    "新生",
    "优惠区间",
    "资质核验",
    "退票费",
    "退票手续费",
    "退票",
    "退款",
    "改签费",
    "改签",
    "变更到站",
    "行李",
    "携带品",
    "香烟",
    "白酒",
    "宠物",
    "动物",
    "自行车",
    "折叠车",
    "充电宝",
    "电池",
    "超重",
    "违章携带",
    "进站",
    "出站",
    "检票",
    "实名制",
    "车票种类",
    "联程车票",
    "通票",
    "违禁品",
    "儿童票",
    "报销凭证",
    "发票",
)
_QUESTION_CUE_RE = re.compile(
    r"怎么|如何|哪些|什么|多少|比例|收费|费用|要钱|扣多少|退吗|退呢|改签吗|"
    r"能.{0,6}吗|可以.{0,6}吗|还能|是否|规定|规则|政策|条件|标准|期限|时间|"
    r"最晚|提前|以后|之前|吗|呢|？|\?"
)
_ELLIPSIS_RE = re.compile(
    r"^(?:那|那么|还有|换成|改成|如果是|要是|同样|这个|它)|"
    r"(?:呢|还能|还可以|收多少|怎么收|最晚|几次|什么时候|比例)[？?。!！\s]*$"
)
_FOLLOW_UP_CUE_RE = re.compile(
    r"^(?:那|那么|还有)|呢|收多少|比例|最晚|什么时候|几次|还能|还可以|"
    r"怎么收|怎么算|如何办理|怎么办|收费吗|要钱吗|需要什么|哪些情况|"
    r"多长时间|提前.{0,6}(?:天|日|小时)"
)
_CLEAN_PREFIX_RE = re.compile(r"^(?:那|那么|还有|如果是|要是|换成|改成)\s*")
_GREETING_RE = re.compile(r"^(?:你好|您好|谢谢|感谢|再见|拜拜|哈哈|嗯|好的?)[。!！\s]*$")
_NON_KNOWLEDGE_RE = re.compile(
    r"查询车次|查票|规划|制定.{0,4}(?:行程|计划)|帮我买|我要买|申请购票|下单|预订|"
    r"申请退票|申请改签|办理退票|办理改签|保存计划|删除计划|重命名|复制计划|"
    r"订单|我的票|出发|到站|乘车人|预算|座位|卧铺|高铁|动车|从.{1,6}到"
)
_CHINESE_DIGITS = {
    "零": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}
_POLICY_TOPIC_TO_BASE: dict[str, str] = {
    "STUDENT_TICKET": "STUDENT_TICKET",
    "REFUND": "REFUND",
    "CHANGE": "CHANGE",
    "BAGGAGE": "BAGGAGE",
    "BICYCLE": "BAGGAGE",
    "PET": "BAGGAGE",
    "POWER_BANK": "BAGGAGE",
    "BATTERY": "BAGGAGE",
    "CHILD_TICKET": "GENERAL_POLICY",
    "INVOICE": "GENERAL_POLICY",
    "SECURITY": "ENTRY_EXIT",
    "PROHIBITED": "PROHIBITED",
    "LATE": "REFUND",
    "MISSED_TRAIN": "REFUND",
}


def _chinese_to_int(text: str) -> int | None:
    if text.isdigit():
        return int(text)
    if not text or any(char not in _CHINESE_DIGITS for char in text):
        return None
    if len(text) == 1:
        return _CHINESE_DIGITS[text]
    if text.startswith("十"):
        return 10 + (_CHINESE_DIGITS.get(text[1], 0) if len(text) > 1 else 0)
    if "十" in text:
        left, _, right = text.partition("十")
        tens = _CHINESE_DIGITS.get(left, 1) * 10
        ones = _CHINESE_DIGITS.get(right, 0) if right else 0
        return tens + ones
    return None


def _detect_topic(text: str) -> tuple[str | None, str | None]:
    for topic, pattern in _TOPIC_PATTERNS:
        if pattern.search(text):
            subtopic: str | None = None
            if topic == "REFUND":
                if _REFUND_AFTER_DEPARTURE_RE.search(text):
                    subtopic = "AFTER_DEPARTURE"
                elif re.search(r"退票费|退票手续费|比例|收费|怎么收|怎么算|多少钱", text):
                    subtopic = "FEE"
            return topic, subtopic
    return None, None


def _subject_terms(text: str) -> list[str]:
    return [term for term in _SUBJECT_TERMS if term in text]


def _negation_terms(text: str) -> list[str]:
    matches = [match.group(0) for match in _NEGATION_RE.finditer(text)]
    return list(dict.fromkeys(matches))


def _time_terms(text: str) -> list[str]:
    found: list[str] = []
    for pattern in _TIME_PATTERNS:
        for match in pattern.finditer(text):
            value = match.group(0).strip()
            if value and value not in found:
                found.append(value)
    return found


def _is_negated_at(text: str, index: int) -> bool:
    prefix = text[max(0, index - 10) : index].strip()
    return bool(_NEGATION_PREFIX_RE.search(prefix))


def _has_positive_abnormal_cause(text: str) -> bool:
    return _find_positive_abnormal_cause(text) is not None


def _find_positive_abnormal_cause(text: str) -> tuple[str, str] | None:
    for keyword, canonical in _ABNORMAL_REASONS:
        start = 0
        while True:
            index = text.find(keyword, start)
            if index < 0:
                break
            if not _is_negated_at(text, index):
                return "ABNORMAL", canonical
            start = index + len(keyword)
    return None


def _has_positive_ordinary_reason(text: str) -> bool:
    for match in _ORDINARY_REASON_RE.finditer(text):
        if not _is_negated_at(text, match.start()):
            return True
    return False


def _mentions_refund_reason(text: str) -> bool:
    if any(keyword in text for keyword, _canonical in _ABNORMAL_REASONS):
        return True
    return bool(_ORDINARY_REASON_RE.search(text))


def _extract_refund_reason(text: str) -> tuple[str, str] | None:
    abnormal = _find_positive_abnormal_cause(text)
    if abnormal is not None:
        return abnormal
    if _has_positive_ordinary_reason(text):
        return "ORDINARY", "个人原因误车"
    return None


def _policy_topic_for(topic: str | None, text: str) -> str | None:
    if topic is None:
        return None
    if topic == "BAGGAGE":
        for keyword, value in (
            ("自行车", "BICYCLE"),
            ("折叠车", "BICYCLE"),
            ("宠物", "PET"),
            ("动物", "PET"),
            ("充电宝", "POWER_BANK"),
            ("电池", "BATTERY"),
        ):
            if keyword in text:
                return value
        return "BAGGAGE"
    if topic == "STUDENT_TICKET":
        return "STUDENT_TICKET"
    if topic == "REFUND":
        return "REFUND"
    if topic == "CHANGE":
        return "CHANGE"
    if topic == "PROHIBITED":
        return "PROHIBITED"
    if topic == "ENTRY_EXIT":
        return "SECURITY" if "安检" in text else "ENTRY_EXIT"
    if topic == "TICKET_TYPES":
        return "TICKET_TYPES"
    return None


def _clean_current(text: str) -> str:
    return _CLEAN_PREFIX_RE.sub("", text.strip()).strip()


def _normalize_standalone(text: str, topic: str | None) -> str:
    normalized = text.strip()
    if topic == "STUDENT_TICKET":
        if "学生优惠票" not in normalized and "学生票" in normalized:
            normalized = normalized.replace("学生票", "学生优惠票")
        if (
            not re.search(r"毕业生|新生", normalized)
            and re.search(r"怎么买|如何买|怎么购买|如何购买|买学生票|购买", normalized)
        ):
            return "购买学生优惠票需要哪些条件"
    if topic == "REFUND" and _REFUND_AFTER_DEPARTURE_RE.search(normalized):
        normalized = re.sub(
            r"列车已经开了|已经开了|车开了|已开",
            "列车开车后",
            normalized,
        )
        return normalized.rstrip("？?！!。 ")
    return normalized


def _normalize_time_phrase(text: str) -> str:
    match = re.search(r"提前\s*([零一二两三四五六七八九十\d]+)\s*(天|日)", text)
    if match is None:
        return text
    number = _chinese_to_int(match.group(1))
    if number is None:
        return text
    return f"开车前{number}天以上退票费怎么收"


def _student_follow_up(current: str) -> str:
    clean = _clean_current(current)
    who = "毕业生" if re.search(r"毕业", clean) else "新生" if "新生" in clean else None
    target = f"{who}购买学生优惠票" if who else "学生优惠票"
    if re.search(r"进站|乘车|检票", clean):
        return f"{target}后如何进站乘车"
    if re.search(r"几次|次数|每学年|当年", clean):
        return f"{who or '学生'}当年可以购买几次学生优惠票"
    if re.search(r"席别|座位", clean):
        return "学生优惠票限于哪些席别"
    if re.search(r"父母|区间|迁居|搬家", clean):
        return "父母迁居时学生优惠票乘车区间怎么办"
    if who and re.search(r"怎么|如何|条件|买|购买", clean):
        return f"{who}如何购买学生优惠票"
    if who == "毕业生":
        return "毕业生如何购买学生优惠票"
    if who == "新生":
        return "新生如何购买学生优惠票"
    return f"{clean} {target}".strip()



__all__ = [
    "_ABNORMAL_REASONS",
    "_ELLIPSIS_RE",
    "_FOLLOW_UP_CUE_RE",
    "_GREETING_RE",
    "_NON_KNOWLEDGE_RE",
    "_POLICY_TOPIC_TO_BASE",
    "_QUESTION_CUE_RE",
    "_REFUND_AFTER_DEPARTURE_RE",
    "_TOPIC_LABELS",
    "_clean_current",
    "_detect_topic",
    "_extract_refund_reason",
    "_has_positive_abnormal_cause",
    "_has_positive_ordinary_reason",
    "_mentions_refund_reason",
    "_negation_terms",
    "_normalize_standalone",
    "_normalize_time_phrase",
    "_policy_topic_for",
    "_student_follow_up",
    "_subject_terms",
    "_time_terms",
]
