"""可复现的轻量中文分词：NFKC/小写后按中文二元组与 ASCII 词元切分。

不依赖词典或网络；否定词（不/未/禁/止等）随相邻汉字保留在二元组中，
查询与索引共用同一分词版本，版本号随索引一同切换。
"""

from __future__ import annotations

import re
import unicodedata

TOKENIZER_VERSION = "cjk-bigram-v1"
_TOKEN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]+|[a-z0-9]+", re.IGNORECASE)


def normalize_text(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


def tokenize(text: str) -> list[str]:
    tokens: list[str] = []
    for match in _TOKEN_RE.findall(normalize_text(text)):
        if match[0].isascii():
            tokens.append(match)
            continue
        if len(match) == 1:
            tokens.append(match)
            continue
        tokens.extend(match[index : index + 2] for index in range(len(match) - 1))
    return tokens
