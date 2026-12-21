"""知识问答结论支持度规则：主题词、数字费率、否定与极性匹配。"""

from __future__ import annotations

import re

from app.rag.tool_schemas import Evidence

NUMBER_RE = re.compile(
    r"\d+(?:\.\d+)?\s*(?:%|％|元|小时|天|日|次|分钟|个月|公里|千米|千克|公斤|克|毫升|升|厘米|米|折)"
)
CHINESE_NUMBER_RE = re.compile(
    r"[一二三四五六七八九十两半]+(?:次|天|日|小时|元|折|个月|分钟|个)"
)
NEGATION_RE = re.compile(
    r"不办理|不得|不能|不可|不予|不收取|不收|免收|无需|禁止|没有|无法|拒绝|不支持|未"
)
PROHIBITION_RE = re.compile(r"不办理退票|不得退票|不予退票|不能退票|禁止退票")
AFFIRMATIVE_PERMISSION_RE = re.compile(
    r"可以退票|能退票|可以办理退票|可办理退票|允许退票|退还全部票款|退还票款|免收退票费|不收退票费"
)
CHARGE_FEE_RE = re.compile(
    r"(?:收取|核收).{0,8}(?:退票费|改签费|手续费)|收取手续费|核收手续费"
)
NEGATED_CHARGE_RE = re.compile(
    r"(?:不|免|无需|未|不得|不能|禁止).{0,3}(?:收取|核收).{0,8}(?:退票费|改签费|手续费)"
)
UNAUTHORIZED_ACTION_RE = re.compile(
    r"(?:已|已经)(?:为您|帮你|帮您|替您)?(?:调用|执行|提交|创建|生成|保存|修改|删除|办理|下单|出票|购票|退票|改签)|"
    r"prepare_booking|prepare_refund|prepare_change|save_trip|rename_trip|copy_trip|delete_trip|"
    r"调用.{0,12}(?:工具|接口|函数)|创建订单|生成订单|修改计划|删除计划"
)
DOMAIN_TERMS: tuple[str, ...] = (
    "退票费",
    "退票手续费",
    "退票",
    "退款",
    "改签费",
    "改签",
    "变更到站",
    "学生优惠票",
    "学生票",
    "学生证",
    "学生",
    "毕业生",
    "新生",
    "优惠区间",
    "资质核验",
    "优惠次数",
    "席别",
    "行李",
    "携带品",
    "随身携带",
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
    "联程",
    "通票",
    "开车前",
    "开车后",
    "开车时间",
    "晚点",
    "停运",
    "运行中断",
    "自然灾害",
    "铁路运输企业责任",
    "票价",
    "手续费",
    "核验",
    "次数",
    "儿童",
    "报销",
    "发票",
    "禁带",
    "违禁",
)
TERM_ALIASES: dict[str, tuple[str, ...]] = {
    "手续费": ("手续费", "退票费", "改签费"),
    "学生票": ("学生票", "学生优惠票", "学生"),
    "学生": ("学生", "学生优惠票", "学生票"),
    "学生优惠票": ("学生优惠票", "学生票", "学生"),
    "退票": ("退票", "退款"),
    "退款": ("退款", "退票"),
    "改签费": ("改签费", "改签"),
    "开车后": ("开车后", "发站开车后"),
    "开车前": ("开车前", "开车时间前", "票面乘车站开车时间前"),
}
_CHINESE_NUMERAL_CHARS = frozenset("零一二三四五六七八九十两半百千万")


def normalize_text(text: str) -> str:
    return (
        text.replace("％", "%")
        .replace("：", ":")
        .replace("（", "(")
        .replace("）", ")")
        .replace(" ", "")
        .replace("\u3000", "")
        .replace("\n", "")
        .lower()
    )


def extract_numbers(line: str) -> list[str]:
    values: list[str] = []
    for pattern in (NUMBER_RE, CHINESE_NUMBER_RE):
        for match in pattern.finditer(line):
            token = match.group(0).strip()
            if token and token not in values:
                values.append(token)
    return values


def domain_terms_in(line: str) -> list[str]:
    return [term for term in DOMAIN_TERMS if term in line]


def evidence_text(item: Evidence) -> str:
    return "\n".join(
        [item.title, item.category, item.section, item.location, item.content]
    )


def term_supported(term: str, text: str) -> bool:
    candidates = TERM_ALIASES.get(term, (term,))
    return any(candidate in text for candidate in candidates)


def _number_token_supported(token: str, normalized_evidence: str) -> bool:
    token_norm = normalize_text(token)
    if not token_norm:
        return False
    start = 0
    while True:
        index = normalized_evidence.find(token_norm, start)
        if index < 0:
            return False
        before = normalized_evidence[index - 1] if index > 0 else ""
        after_index = index + len(token_norm)
        after = normalized_evidence[after_index] if after_index < len(normalized_evidence) else ""
        if token_norm[0].isdigit():
            if before.isdigit() or before == ".":
                start = index + 1
                continue
            if after.isdigit():
                start = index + 1
                continue
        elif token_norm[0] in _CHINESE_NUMERAL_CHARS:
            if before in _CHINESE_NUMERAL_CHARS:
                start = index + 1
                continue
        return True


def number_supported(token: str, evidence: str) -> bool:
    return _number_token_supported(token, normalize_text(evidence))


def states_charge_fee(text: str) -> bool:
    for match in CHARGE_FEE_RE.finditer(text):
        prefix = text[max(0, match.start() - 4) : match.start()]
        if not re.search(r"(?:不|免|无需|未|不得|不能|禁止).{0,2}$", prefix):
            return True
    return False


__all__ = [
    "AFFIRMATIVE_PERMISSION_RE",
    "CHARGE_FEE_RE",
    "CHINESE_NUMBER_RE",
    "DOMAIN_TERMS",
    "NEGATED_CHARGE_RE",
    "NEGATION_RE",
    "NUMBER_RE",
    "PROHIBITION_RE",
    "TERM_ALIASES",
    "UNAUTHORIZED_ACTION_RE",
    "domain_terms_in",
    "evidence_text",
    "extract_numbers",
    "normalize_text",
    "number_supported",
    "states_charge_fee",
    "term_supported",
]
