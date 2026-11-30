from app.agent_tool_catalog import definitions,schemas,validate
import pytest

def test_catalogue_contains_executable_handlers_with_typed_permission_metadata():
    from app.agent_tools import TOOL_REGISTRY
    policies=definitions()
    assert set(TOOL_REGISTRY)<=set(policies)
    assert {'ingest_web_source','add_to_research_queue','remove_from_research_queue','scan_official'}<=set(policies)
    for policy in policies.values():
        assert policy.args_schema and policy.description and policy.errors and policy.actionable_error
        assert policy.confirmation==(policy.level in {'reversible','costly'})
        assert not(policy.guest and policy.level=='costly')
    assert {s['function']['name'] for s in schemas(owner=True,kernel=True,granted={n for n,p in policies.items() if p.level in {'reversible','costly'}})}==set(policies)
    assert not {n for n,p in policies.items() if p.level in {'reversible','costly'}}&{s['function']['name'] for s in schemas(owner=True)}
    assert 'ingest_web_source' not in {s['function']['name'] for s in schemas(owner=False)}

@pytest.mark.parametrize('name',['change_login_code','read_api_key','delete_database','delete_conversation','configure_model'])
def test_prohibited_tools_cannot_register_or_execute(name):
    assert name not in definitions()
    with pytest.raises(ValueError):validate(name,{})

WRITE_ARGUMENTS={
 'add_to_research_queue':{'symbol':'AMD'},'remove_from_research_queue':{'symbol':'AMD'},
 'review_filing':{'source_id':'11111111-1111-4111-8111-111111111111','decision':'accepted'},
 'fetch_sec':{'symbol':'AMD'},'refresh_sec':{'symbol':'AMD'},
 'analyze':{'symbol':'AMD','source_id':'11111111-1111-4111-8111-111111111111'},
 'import':{'symbol':'AMD','source_id':'11111111-1111-4111-8111-111111111111'},
 'index':{},'forecast':{'symbol':'AMD'},
 'ingest_web_source':{'url':'https://example.org/amd'},
 'initialize_prices':{'symbol':'AMD'},'scan_official':{'symbol':'AMD'},
 'start_historical_replay':{'symbol':'AMD','decision_date':'2025-01-02'},
 'revise_forecast':{'symbol':'AAPL','version_id':'11111111-1111-4111-8111-111111111111'},
 'retry_document_index':{'document_id':'11111111-1111-4111-8111-111111111111'},
 'translate_content':{'kind':'analysis','record_id':'11111111-1111-4111-8111-111111111111'},
 'review_knowledge_candidate':{'candidate_id':'11111111-1111-4111-8111-111111111111','approved':True},
 'import_sources':{'source_type':'sec','source_ids':['11111111-1111-4111-8111-111111111111']},
 'save_material_evidence':{'symbol':'AMD','title':'Test Title','source_url':'https://example.com','published_at':'2026-10-10','content':'Test Content'},
 'withdraw_knowledge_document':{'document_id':'11111111-1111-4111-8111-111111111111'},
 'remember':{'kind':'preference','topic':'currency_unit','text':'金额用亿美元','quote':'以后金额用亿美元'},
 'forget':{'item_id':'#1a2b3c4d'},
'save_skill':{'name':'异动归因','description':'拆解异动。','body':'1. 读走势。','allowed_tools':['query_stock_prices']},
 'create_routine':{'name':'每小时新闻','instruction':'找一条新闻','schedule_kind':'hourly'},
 'update_routine':{'routine_id':'11111111-1111-4111-8111-111111111111','enabled':False},
 'delete_routine':{'routine_id':'11111111-1111-4111-8111-111111111111'},
 'record_trade':{'kind':'buy','symbol':'INTC','quantity':100,'price':80},
 'set_available_funds':{'amount':5000},
 'set_position_plan':{'symbol':'INTC','stop_price':70},
 'create_bot':{'name':'研究员'},'update_bot':{'bot_id':'11111111-1111-4111-8111-111111111111','pinned':True},
 'delete_transaction':{'transaction_id':'11111111-1111-4111-8111-111111111111'},
 'manage_skill':{'action':'disable','skill_id':'11111111-1111-4111-8111-111111111111'},
 'set_default_model':{'name':'alpha'},'set_model_role':{'role':'judge'},'set_channel_prefs':{'mode':'all','channels':['telegram']},'apply_role_template':{'template':'定投'},'undo_role_template':{},
 'record_view':{'symbol':'NVDA','text':'估值太高','quote':'我觉得估值太高'},'drop_view':{'symbol':'NVDA'},
 'record_thesis':{'symbol':'NVDA','text':'估值太高','quote':'我觉得估值太高','assumptions':[{'text':'毛利率守在 70% 以上','kind':'numeric','metric':'gross_margin','comparator':'gte','threshold_low':0.7}]},
 'update_assumptions':{'symbol':'NVDA','changes':[{'op':'withdraw','number':1}]},
 'rate_alert':{'verdict':'not_useful','symbol':'INTC','quote':'刚才英特尔那条没用'},
 'rate_answer':{'verdict':'bad','reason':'数据太旧了'},
 'report_missed':{'what':'英伟达 11-17 跌了 6% 没提醒我','symbol':'NVDA'},
 'follow_up':{'what':'看 ARDT 财报后的股价反应','due':'2099-01-02 09:00'},'cancel_follow_up':{'follow_up_id':7},
 'set_watch_rule':{'symbol':'INTC','metric':'day_change','levels':[{'threshold':10,'level':'remind'}],'quote':'英特尔涨跌 10% 提醒我'},'delete_watch_rule':{'rule_id':'11111111-1111-4111-8111-111111111111'},
 'set_watch_preset':{'key':'concentration','enabled':False},'set_alert_settings':{'sensitivity':'quiet'},
}


def test_every_server_write_has_a_tokenless_security_probe():
    assert set(WRITE_ARGUMENTS)=={p.name for p in definitions().values() if p.level in {'reversible','costly'}}

@pytest.mark.parametrize('name',WRITE_ARGUMENTS)
def test_no_server_write_can_bypass_consent_through_public_dispatch(name,monkeypatch):
    import asyncio
    from app.agent_workflow import tools
    from app.agent_workflow.state import AgentRuntimeContext
    monkeypatch.setattr(tools,'owner_credential_matches',lambda _:True)
    context=AgentRuntimeContext('custom','test','dummy',identity_credential='owner',executor=lambda *_:pytest.fail('business I/O without a confirmation'))
    response=asyncio.run(tools.invoke(name,WRITE_ARGUMENTS[name],context))
    assert response['error_code']=='confirmation_required'
