import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import HTTPException

from app.agent_chat_stream import _failure_notice
from app.agent_workflow import consent
from app.agent_workflow.models import AgentConsent
from app.agent_workflow.state import AgentRuntimeContext
from app.database import Base, SessionLocal, engine
from app.knowledge.remote import KnowledgeOffline


NOTICES = {
    'chat_context_too_large': '这段对话太长了，超过了当前模型一次能读的量，我没能答完。再发一次也一样；先发「/压缩」把对话压一压，或者开个新对话再问我。',
    'pending_request_expired': '这张卡片已经过期了，我什么都没做。你直接打字告诉我怎么选，或者再说一次要做什么。',
    'pending_request_mismatch': '这张卡片已经不是最新的那张了，我什么都没做。按最新那张卡片操作，或者再跟我说一次。',
    'task_token_cap': '这个任务的用量到了给它设的上限，我先停下了。原样重跑也会停在同一个地方；把范围缩小一点再让我做。',
    'workflow_incomplete': '抱歉，我写到一半意外中断了，没能答完。你再发一次试试。',
    'provider_protocol_invalid': '模型服务这次回来的内容用不了，我没能答完。你再发一次；连着出现的话，等一会儿再试。',
}


@pytest.mark.parametrize('code,expected', NOTICES.items())
def test_registered_failure_notice(code, expected):
    notice = _failure_notice(HTTPException(502, code))
    assert notice == expected and code not in notice


@pytest.mark.parametrize('code', ['chat_context_too_large', 'task_token_cap'])
def test_retry_does_not_claim_to_fix_limits(code):
    assert '请再发一次' not in _failure_notice(HTTPException(502, code))


def test_unknown_failure_fallback():
    notice = _failure_notice(HTTPException(502, 'unknown_failure'))
    assert notice == '抱歉，这次我没能答完。你再发一次试试；要是连着几次都这样，等一会儿再问，或者换个说法。'
    assert '没能答完' in notice


def test_knowledge_offline_copy():
    assert KnowledgeOffline.hint == '知识库检索服务当前不可用，本轮请不依赖知识库继续回答。'
    assert 'Mac' not in KnowledgeOffline.hint
    assert KnowledgeOffline.code == 'knowledge_offline'


async def emit(_):
    pass


def expired_card():
    return {'id': 'clarify-1', 'reason': 'missing_information', 'question': '选哪一项？',
            'expires_at': (datetime.now(UTC) - timedelta(minutes=1)).isoformat(),
            'choices': [{'label': '微软', 'value': 'reply:微软'}]}


