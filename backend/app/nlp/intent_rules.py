"""第二层业务意图的规则判定；与第一层监督标签分离。"""

from __future__ import annotations

import re

from app.nlp.labels import TRANSACTION_INTENTS, BusinessIntent
from app.nlp.normalizers import find_location_spans, find_train_number
from app.nlp.schemas import RuleConfidence

_OUT_OF_SCOPE_RE = re.compile(
    r"写.{0,4}代码|编程|Python|股票|天气|机票|航班|酒店|外卖|翻译|数学题|电影|听歌|游戏",
    re.IGNORECASE,
)
_GENERAL_RE = re.compile(
    r"你好|您好|谢谢|感谢|辛苦|再见|拜拜|你是谁|你会什么|在吗|早上好|晚上好|哈哈"
)
_POLICY_RE = re.compile(
    r"(?:退票|改签|儿童|学生|报销|发票|行李|携带|自行车|宠物|充电宝|电池|安检|违禁|误车|迟到)"
    r".{0,4}(?:规定|规则|政策)|(?:规定|政策|规则)|能带|可以带|能不能带|可不可以带|"
    r"带.{1,8}吗|怎么收费|退票费怎么算|铁路.{0,2}(?:规定|政策)"
)
_POLICY_DOMAIN_RE = re.compile(
    r"退票|退款|改签|学生优惠票|学生票|学生优惠|毕业生|新生|儿童票|优惠票|"
    r"行李|携带品|随身携带|香烟|白酒|宠物|动物|自行车|折叠车|充电宝|电池|"
    r"安检|违禁|禁带|误车|迟到|开车后|开车前|晚点|停运|运行中断|进站|出站|"
    r"检票|报销|发票|车票的种类|车票种类|联程车票|通票|变更到站|优惠区间|"
    r"资质核验|改签费|退票费|退吗|退呢"
)
_POLICY_ASK_RE = re.compile(
    r"怎么收|怎么算|如何|哪些|什么|多少比例|比例|怎么|吗|呢|？|\?|还能|是否|"
    r"规定|规则|政策|条件|标准|期限|最晚|提前|能.{0,6}吗|可以.{0,6}吗|"
    r"要手续费|收费吗|免费吗|怎么办理|如何办理"
)
_TRANSACTION_COMMAND_RE = re.compile(
    r"申请退票|申请改签|办理退票|办理改签|帮我退|帮我改|我要退|我要改|"
    r"确认退票|确认改签|退掉|把.{0,8}退|提交退票|提交改签"
)
_TICKET_TARGET_RE = re.compile(
    r"小王|小李|小张|小陈|本人|我的|订单|票号|这张|那张|返程票|去程票|已购|"
    r"如果|要是|假设|退了|改签了"
)
_ESTIMATE_RE = re.compile(
    r"试算|扣多少|要扣多少|退票费|手续费|要多少钱|如果退|退了.*(?:多少|钱)|"
    r"只退.*(?:钱|多少)|估算.*费用|算一下.*(?:退|改)|改签.*多少钱|退票.*多少钱"
)
_REFUND_RE = re.compile(
    r"退票|退款|申请退|办理退|退掉|把.{0,8}退|"
    r"(?:只|仅|帮我|我要|申请|办理)?退[^，。,.；;！!？?]{0,40}(?:票|款)"
)
_CHANGE_RE = re.compile(r"改签|换签|申请改|办理改")
_BOOK_RE = re.compile(
    r"买票|购票|订票|预订|预定|帮我买|我要买|购买|下单|申请购票|办理购票|出票|"
    r"所有人的票|全部人的票|全员票|"
    r"(?:买|购|订)(?:去程|返程|回程|单程)|"
    r"买(?!过)[^，。；;！!？?]{0,12}(?:票|往返|车票|出行|段|区间)"
)
_QUERY_ORDER_RE = re.compile(r"订单|我的票|已购票|买过的票|查询订单")
_ORDER_QUERY_CUE_RE = re.compile(
    r"订单.{0,4}(?:状态|详情|信息|记录|列表|号)|"
    r"(?:查看|查询|查一下|查下|看一下|核对|确认).{0,8}订单|"
    r"我的订单|所有订单|历史订单|已出票|已退票|已改签|部分退票"
)
_CONFIRM_BOOKING_RE = re.compile(
    r"^(?:确认|确定|同意)[，,\s]*(?:模拟)?\s*"
    r"(?:购票|出票|下单|购买|办理(?:模拟)?(?:购票|出票))"
)
_CONFIRM_REFUND_RE = re.compile(
    r"^(?:确认|确定|同意)[，,\s]*(?:模拟)?\s*"
    r"(?:退票|退款|办理(?:模拟)?(?:退票|退款))"
)
_CONFIRM_CHANGE_RE = re.compile(
    r"^(?:确认|确定|同意)[，,\s]*(?:模拟)?\s*"
    r"(?:改签|办理(?:模拟)?改签)"
)
_NEGATIVE_REFUND_RE = re.compile(
    r"(?:先|暂|暂时|现在|目前)?不(?:要|用|再|需要|打算|准备)?退票|"
    r"别退票|不用退票|不需要退票|不退了|退票[^，。,.；;]{0,4}(?:先不|不了|算了)"
)
_NEGATIVE_BOOK_RE = re.compile(
    r"(?:先|暂|暂时|现在|目前)?不(?:要|用|再|需要|打算|准备)?(?:买|购|订|预订|预定|下单|出票)|"
    r"别(?:买|购|订|预订|预定|下单|出票)|"
    r"不用(?:买|购|订)|不需要(?:买|购|订)|"
    r"(?:买|订|购)[^，。,.；;]{0,4}(?:先不|不了|算了)"
)
_MODIFY_RE = re.compile(
    r"修改.{0,4}(?:计划|行程|返程|去程|日期|时间|座位|席别|人数|预算)|改计划|"
    r"调整.{0,4}(?:计划|行程)|改到|改成|换成|换到|调到|只改|改一下|改下|"
    r"晚一小时|提前|推迟|返程改|去程改|第.{1,4}套.{1,8}配"
)
_AMBIGUOUS_TARGET_RE = re.compile(r"只改(?P<p>小王|小李|小张|小陈|本人|我)的(?P<s>返程|回程|去程)")
_RENAME_RE = re.compile(r"重命名|改名|改名为|标题改|计划.{0,4}取名|给.{0,4}计划.{0,4}起名")
_COPY_RE = re.compile(r"复制.{0,4}(?:计划|行程)|拷贝.{0,4}(?:计划|行程)|计划.{0,2}复制")
_SAVE_RE = re.compile(r"(?<!已)(?:保存.{0,4}(?:计划|行程|当前|这个)?|存下来|存一下)")
_LIST_RE = re.compile(
    r"(?:我的|已保存|所有|有哪些|列出).{0,6}(?:计划|行程)|(?:计划|行程)列表|"
    r"查看.{0,4}已保存(?:的)?(?:计划|行程)"
)
_LOAD_RE = re.compile(
    r"打开.{0,6}(?:计划|行程)|(?:查看|加载|读取|显示).{0,6}第.{1,4}(?:个|项)?(?:计划|行程)|"
    r"(?:加载|读取).{0,4}(?:计划|行程)|(?:计划|行程)详情"
)
_DELETE_RE = re.compile(r"(?:删除|删掉|删了|去掉|清除|取消).{0,4}(?:计划|行程)")
_COMPARE_RE = re.compile(r"比较|对比|比一比|哪个便宜|哪个更快|哪个划算|差别|差异")
_RECOMMEND_RE = re.compile(r"推荐|建议|哪个好|哪套好|选哪个|帮我选|挑一个")
_PLAN_RE = re.compile(
    r"规划|制定.{0,6}(?:行程|计划)|行程规划|安排.{0,6}(?:行程|出行)|做个.{0,4}计划|"
    r"计划.{0,4}(?:去|到|行程|往返)|去.{0,6}(?:旅游|旅行|玩)|往返.{0,6}行程|周末.{0,4}去"
)
_RESUME_RE = re.compile(r"继续|接着|然后呢|接下来")
_CONFIRM_WORD_RE = re.compile(r"确认|确定|同意|就按这个办|按这个办|没问题|^好的?[，,。！!\s]*$")
_PURE_CONFIRM_RE = re.compile(
    r"^(?:确认|确定|同意|好的?|可以|没问题|是的|对|嗯)[，,。.!！\s]*"
    r"(?:就按这个办|按这个办|办吧|吧|的)?[。.!！\s]*$"
)
_OVERRIDE_RE = re.compile(r"不过|但是|但|换成|改成|改到|换到")
_CANCEL_RE = re.compile(r"^(?:算了|取消|不用了|不要了|暂停|等等|先不(?:办|要)|别办|停止|终止)")
_PASSENGER_RE = re.compile(r"小王|小李|小张|小陈|本人|我的")
_ORDER_REF_RE = re.compile(r"订单(?:号)?\s*[:：]?\s*([A-Za-z0-9-]{3,})")
_TRIP_TITLE_RE = re.compile(
    r"(?:重命名为|改名为|取名为|标题改为|标题改成|命名为)\s*(?P<title>[^\s，。,.；;！!？?]{1,20})"
)
_ORDINAL_RE = re.compile(r"第(?P<n>[一二两三四五六七八九十\d]+)(?P<unit>套|个|项)")
_CURRENT_OPTION_RE = re.compile(
    r"(?:这|该|上述|当前)(?:两|几|三)?(?:套|个|些)?(?:方案|选项|车次|候选)|这两套|这些方案"
)
_CURRENT_TRIP_RE = re.compile(r"(?:当前|这个|该|刚才的?|此)(?:计划|行程)")


def confirmation_invalidated_for_text(text: str) -> bool:
    return bool(_CONFIRM_WORD_RE.search(text) and _OVERRIDE_RE.search(text))


def normalize_confirmation_intents(
    intents: list[BusinessIntent], *, invalidated: bool
) -> list[BusinessIntent]:
    if not invalidated or BusinessIntent.CONFIRM not in intents:
        return list(intents)
    normalized: list[BusinessIntent] = [
        item for item in intents if item is not BusinessIntent.CONFIRM
    ]
    if not normalized:
        normalized.append(BusinessIntent.MODIFY_TRIP)
    return normalized


def requires_user_confirmation(intents: list[BusinessIntent]) -> bool:
    return any(item in TRANSACTION_INTENTS for item in intents)


def apply_confirmation_rules(
    text: str,
    intents: list[BusinessIntent],
    *,
    fallback_invalidated: bool = False,
) -> tuple[list[BusinessIntent], bool]:
    invalidated = fallback_invalidated or confirmation_invalidated_for_text(text)
    return normalize_confirmation_intents(intents, invalidated=invalidated), invalidated


def detect_intents(text: str) -> tuple[list[BusinessIntent], RuleConfidence, bool]:
    if _OUT_OF_SCOPE_RE.search(text):
        return [BusinessIntent.OUT_OF_SCOPE], "HIGH", False
    if _CANCEL_RE.search(text) and "计划" not in text and "行程" not in text:
        return [BusinessIntent.CANCEL], "HIGH", False
    if _RESUME_RE.search(text) and not re.search(r"买|退|改签|订|查票", text):
        return [BusinessIntent.RESUME_TASK], "HIGH", False
    intents: list[BusinessIntent] = []
    confirmed_word = bool(_CONFIRM_WORD_RE.search(text))
    confirmation_invalidated = confirmation_invalidated_for_text(text)
    transaction_command = bool(_TRANSACTION_COMMAND_RE.search(text))
    order_query_context = bool(
        ("订单" in text and not transaction_command)
        or (
            _ORDER_QUERY_CUE_RE.search(text)
            and not re.search(
                r"退掉|把.{0,8}退|申请退|办理退|申请改|办理改|改签|我要退|我要改|帮我退|帮我改",
                text,
            )
        )
    )
    negative_booking = bool(_NEGATIVE_BOOK_RE.search(text))
    if negative_booking and not order_query_context and not re.search(
        r"退票|退款|改签|规划|行程|计划", text
    ):
        return [BusinessIntent.CANCEL], "HIGH", False
    negative_refund = bool(_NEGATIVE_REFUND_RE.search(text))
    if negative_refund and not order_query_context:
        return [BusinessIntent.CANCEL], "HIGH", False
    confirm_booking_phrase = bool(_CONFIRM_BOOKING_RE.match(text.strip()))
    confirm_refund_phrase = bool(_CONFIRM_REFUND_RE.match(text.strip()))
    confirm_change_phrase = bool(_CONFIRM_CHANGE_RE.match(text.strip()))
    if (
        (confirm_booking_phrase or confirm_refund_phrase or confirm_change_phrase)
        and not confirmation_invalidated
        and not order_query_context
    ):
        return [BusinessIntent.CONFIRM], "HIGH", False
    if _RENAME_RE.search(text):
        intents.append(BusinessIntent.RENAME_TRIP)
    if _COPY_RE.search(text):
        intents.append(BusinessIntent.COPY_TRIP)
    if _SAVE_RE.search(text):
        intents.append(BusinessIntent.SAVE_TRIP)
    if _LIST_RE.search(text):
        intents.append(BusinessIntent.LIST_TRIPS)
    if _LOAD_RE.search(text):
        intents.append(BusinessIntent.LOAD_TRIP)
    if _DELETE_RE.search(text):
        intents.append(BusinessIntent.DELETE_TRIP)
    if _MODIFY_RE.search(text):
        intents.append(BusinessIntent.MODIFY_TRIP)
    if _COMPARE_RE.search(text):
        intents.append(BusinessIntent.COMPARE_OPTIONS)
    if _RECOMMEND_RE.search(text):
        intents.append(BusinessIntent.RECOMMEND_OPTION)
    if _PLAN_RE.search(text) and not (
        BusinessIntent.MODIFY_TRIP in intents and not re.search(r"规划|制定|安排", text)
    ):
        intents.append(BusinessIntent.PLAN_TRIP)
    policy_question = bool(
        _POLICY_RE.search(text)
        or (
            _POLICY_DOMAIN_RE.search(text)
            and _POLICY_ASK_RE.search(text)
            and not _TRANSACTION_COMMAND_RE.search(text)
        )
    )
    if policy_question:
        intents.append(BusinessIntent.QUERY_POLICY)
    estimate = bool(_ESTIMATE_RE.search(text))
    if estimate and not (policy_question and not _TICKET_TARGET_RE.search(text)):
        intents.append(BusinessIntent.ESTIMATE_FEE)
    elif (
        not policy_question
        and not confirmation_invalidated
        and _REFUND_RE.search(text)
        and not re.search(r"规定|政策|规则", text)
    ):
        if not order_query_context:
            intents.append(BusinessIntent.REFUND_TICKET)
    elif (
        not policy_question
        and not confirmation_invalidated
        and _CHANGE_RE.search(text)
        and not re.search(r"规定|政策|规则", text)
    ):
        if not order_query_context:
            intents.append(BusinessIntent.CHANGE_TICKET)
    if (
        _BOOK_RE.search(text)
        and not confirm_booking_phrase
        and not order_query_context
        and not negative_booking
    ):
        intents.append(BusinessIntent.BOOK_TICKET)
    if _QUERY_ORDER_RE.search(text) and not any(
        item in intents
        for item in (
            BusinessIntent.BOOK_TICKET,
            BusinessIntent.CHANGE_TICKET,
            BusinessIntent.REFUND_TICKET,
            BusinessIntent.ESTIMATE_FEE,
        )
    ):
        intents.append(BusinessIntent.QUERY_ORDER)
    if re.search(r"经停|停靠|车次详情|时刻表|车次信息", text) or (
        find_train_number(text) is not None
        and re.search(r"详情|几点|时刻|经停|停靠|到站|发车", text)
    ):
        intents.append(BusinessIntent.QUERY_TRAIN_DETAIL)
    if re.search(
        r"查票|查车次|车次查询|有哪些车|有没有车|几点的车|搜.{0,4}车|余票|票价|价格|"
        r"多少钱|几点出发|几点到|多久|多长时间",
        text,
    ):
        if not any(
            item in intents
            for item in (
                BusinessIntent.COMPARE_OPTIONS,
                BusinessIntent.RECOMMEND_OPTION,
                BusinessIntent.ESTIMATE_FEE,
            )
        ):
            intents.append(BusinessIntent.SEARCH_TRAIN)
    if not intents:
        if (
            _CONFIRM_WORD_RE.search(text)
            and not order_query_context
            and not negative_booking
            and (_PURE_CONFIRM_RE.match(text.strip()) or confirmed_word)
        ):
            if confirmed_word and not _OVERRIDE_RE.search(text):
                intents.append(BusinessIntent.CONFIRM)
        if _GENERAL_RE.search(text) and not intents:
            intents.append(BusinessIntent.GENERAL_CHAT)
        if not intents and find_location_spans(text):
            if re.search(r"往返|预算|一共|每人|两个人|行程|旅游|玩", text):
                intents.append(BusinessIntent.PLAN_TRIP)
            else:
                intents.append(BusinessIntent.SEARCH_TRAIN)
                return intents, "MEDIUM", confirmation_invalidated
        if not intents:
            return [BusinessIntent.GENERAL_CHAT], "LOW", confirmation_invalidated
    if (
        BusinessIntent.CONFIRM not in intents
        and confirmed_word
        and not order_query_context
        and not negative_booking
        and _PURE_CONFIRM_RE.match(text.strip())
    ):
        intents = [BusinessIntent.CONFIRM]
    intents = normalize_confirmation_intents(intents, invalidated=confirmation_invalidated)
    return intents, "HIGH", confirmation_invalidated

__all__ = [
    "apply_confirmation_rules",
    "confirmation_invalidated_for_text",
    "detect_intents",
    "normalize_confirmation_intents",
    "requires_user_confirmation",
    "_AMBIGUOUS_TARGET_RE",
    "_CURRENT_OPTION_RE",
    "_CURRENT_TRIP_RE",
    "_ORDINAL_RE",
    "_ORDER_REF_RE",
    "_PASSENGER_RE",
    "_TRIP_TITLE_RE",
]
