from __future__ import annotations

STUDENT_URL = "https://kyfw.12306.cn/otn/gonggao/student.html"


def ask_response(answer: str, citation: dict[str, object]) -> dict[str, object]:
    return {
        "answer": answer,
        "citations": [citation],
        "status": "ANSWERED",
        "reason_code": None,
        "official_lookup_url": "https://www.12306.cn/",
        "resolution": {
            "original_query": "历史引用回读测试",
            "resolved_query": "历史引用回读测试",
            "topic": "STUDENT_TICKET",
            "topic_label": "学生优惠票",
            "subtopic": None,
            "conditions": {"policy_topic": "STUDENT_TICKET"},
            "subject_terms": ["学生优惠票"],
            "negation": [],
            "time_terms": [],
            "followed_from": None,
            "carried_context": [],
            "topic_changed": False,
            "cleared_context": [],
            "is_followup": False,
            "is_knowledge": True,
            "explanation": ["测试受控响应"],
        },
        "validation": {
            "citation_existence": {
                "checked": True,
                "valid": True,
                "referenced_ids": ["E1"],
                "invalid_ids": [],
                "provided_ids": ["E1"],
            },
            "conclusion_support": {
                "checked": True,
                "supported": True,
                "violations": [],
                "numbers_checked": [],
            },
            "blocked_reasons": [],
        },
        "sufficiency": {
            "level": "SUFFICIENT",
            "sufficient": True,
            "requires_clarification": False,
            "missing_fields": [],
            "reasons": [],
            "conflicts": [],
            "official_lookup_url": "https://www.12306.cn/",
        },
        "missing_fields": [],
    }


def citation_payload(
    document_id: str,
    chunk_id: str,
    version: str,
    title: str,
    excerpt: str,
) -> dict[str, object]:
    return {
        "index": 1,
        "evidence_id": "E1",
        "chunk_id": chunk_id,
        "document_id": document_id,
        "version": version,
        "title": title,
        "publisher": "中国铁路12306网站",
        "category": "优惠与特殊票种",
        "source_url": STUDENT_URL,
        "section": "常见问题 > 学生 > 历史版本",
        "location": "问答 1（原文段落 1）",
        "excerpt": excerpt,
        "verified_at": "2026-12-20",
        "available": True,
        "unavailable_reason": None,
        "reader_url": f"/api/knowledge/{document_id}?version={version}",
    }
