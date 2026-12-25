"""Staged delivery planning, source attribution and publication invariants."""
import copy
import uuid
from concurrent.futures import ThreadPoolExecutor
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select,func
import config
import main
from database import DeliveryPlan, Task, WorkEstimate, Membership, PlanRevision
from routers.delivery import process_one_plan

SOURCE='Customers should be able to track their orders.'


@pytest.mark.parametrize('code,category', [(400,'provider_request'),(401,'provider_credentials'),(403,'provider_credentials'),(404,'provider_model'),(429,'provider_quota'),(503,'provider_unavailable')])
def test_provider_failure_does_not_expose_payload(code, category):
    from google.genai.errors import ClientError
    from routers.delivery import generation_failure
    error = ClientError(code, {'error': {'message': 'PRIVATE_KEY_AND_SOURCE', 'code': code}})
    result, message = generation_failure(error)
    assert result == category
    assert 'PRIVATE_KEY_AND_SOURCE' not in message and len(message) <= 300


def test_provider_quota_is_saved_as_actionable_failure(client,draft,store,monkeypatch,caplog):
    from google.genai.errors import ClientError
    base=draft[3]+'/'+draft[4]['id']
    client.post(base+'/generate',json={'version':1})
    def fail(*args):
        raise ClientError(429, {'error': {'code':429,'message':'PRIVATE_KEY_AND_SOURCE'}})
    monkeypatch.setattr('llm.generate_delivery_stage',fail)
    assert process_one_plan()
    failed=client.get(base).json()
    assert failed['status']=='Failed' and 'quota' in failed['error']
    assert 'PRIVATE_KEY_AND_SOURCE' not in caplog.text
    assert 'category=provider_quota' in caplog.text


def requirement_output():
    return {'requirements':[{'key':'R1','title':'Order tracking','outcome':SOURCE,'acceptance':'Customers only see their own orders',
        'basis':'Explicit','source_quote':SOURCE,'rationale':'','included':True,'exclusion_reason':''}],
        'questions':[{'key':'RQ1','text':'Which order statuses should be visible?','blocking':True,'answer':''}],
        'assumptions':['Existing customer accounts are available']}


def task_output():
    return {'tasks':[{'key':'T1','title':'Build order status API','description':'Authorize access to order status',
        'acceptance':'An unrelated account cannot read an order','requirement_keys':['R1'],'required_role':'Backend SDE',
        'required_skills':['Python'],'remaining_min_minutes':120,'remaining_max_minutes':240,'estimate_basis':'Existing order storage is reusable','depends_on':[]},
        {'key':'T2','title':'Build tracking screen','description':'Display the authorized order status',
        'acceptance':'Show loading, error and current status','requirement_keys':['R1'],'required_role':'Frontend SDE',
        'required_skills':['JavaScript'],'remaining_min_minutes':180,'remaining_max_minutes':360,'estimate_basis':'Existing component system','depends_on':['T1']}],
        'questions':[],'assumptions':['Order API contract is agreed']}


@pytest.fixture
def draft(client,project,monkeypatch):
    monkeypatch.setattr(config,'AI_ENABLED',True)
    monkeypatch.setattr('llm.generate_delivery_stage',lambda stage,*args:requirement_output() if stage=='requirements' else task_output())
    user,w,p=project
    base=f"/api/projects/{p['id']}/plans"
    body={'request_id':str(uuid.uuid4()),'title':'Order tracking delivery','brief':SOURCE}
    response=client.post(base,json=body)
    assert response.status_code==201,response.text
    return user,w,p,base,response.json(),body


def requirements_review(client,draft):
    base=draft[3]+'/'+draft[4]['id']
    r=client.post(base+'/generate',json={'version':1});assert r.status_code==200,r.text
    assert process_one_plan()
    result=client.get(base).json();assert result['status']=='Requirements review',result
    return base,result


def technical_review(client,draft):
    base,p=requirements_review(client,draft)
    p['data']['questions'][0]['answer']='Paid, shipped and delivered'
    saved=client.put(base,json={'version':p['version'],'data':p['data']});assert saved.status_code==200,saved.text
    p=saved.json()
    r=client.post(base+'/approve-requirements',json={'version':p['version'],'acknowledge_assumptions':True});assert r.status_code==200,r.text
    assert process_one_plan()
    p=client.get(base).json();assert p['status']=='Plan review',p
    return base,p


def test_create_idempotence_and_no_tasks(client,draft,store):
    assert client.post(draft[3],json=draft[5]).json()['id']==draft[4]['id']
    assert client.post(draft[3],json={**draft[5],'title':'Different'}).status_code==409
    with store() as db:
        assert db.scalar(select(func.count()).select_from(Task))==0
    assert client.get(draft[3]+'/'+draft[4]['id']+'/history').json()[0]['version']==1


def test_review_gates_and_atomic_publication(client,draft,store):
    base,p=requirements_review(client,draft)
    assert client.post(base+'/approve-requirements',json={'version':p['version'],'acknowledge_assumptions':True}).status_code==422
    # A stale version cannot change the reviewed source/requirements.
    assert client.put(base,json={'version':1,'data':p['data']}).status_code==409
    p['data']['questions'][0]['answer']='Paid, shipped and delivered'
    p=client.put(base,json={'version':p['version'],'data':p['data']}).json()
    assert client.post(base+'/approve-requirements',json={'version':p['version']}).status_code==422
    assert client.post(base+'/approve-requirements',json={'version':p['version'],'acknowledge_assumptions':True}).status_code==200
    assert process_one_plan()
    p=client.get(base).json()
    assert p['missing_coverage']==[] and p['blocking_questions']==[]
    with store() as db: assert db.scalar(select(func.count()).select_from(Task))==0
    body={'version':p['version'],'acknowledge_assumptions':True}
    published=client.post(base+'/publish',json=body)
    assert published.status_code==200,published.text
    assert published.json()['status']=='Published'
    assert client.post(base+'/publish',json=body).json()['published_tasks']==published.json()['published_tasks']
    with store() as db:
        tasks=list(db.scalars(select(Task).order_by(Task.id)))
        assert len(tasks)==2 and all(t.assignee_id is None and not t.due_date for t in tasks)
        assert all(t.delivery_plan_id==p['id'] for t in tasks)
        assert db.get(WorkEstimate,tasks[1].id).data['depends_on']==[tasks[0].id]
        assert db.get(DeliveryPlan,p['id']).created_by==draft[0]['id']
    assert client.put(base,json={'version':published.json()['version'],'data':p['data']}).status_code==409
    # A deleted task is never re-created by an acceptance replay.
    first=published.json()['published_tasks'][1]['id']
    assert client.delete(f"/api/projects/{draft[2]['id']}/tasks/{first}").status_code==204
    assert len(client.post(base+'/publish',json=body).json()['published_tasks'])==1


def test_invalid_model_batch_no_partial_result(client,draft,monkeypatch,store):
    wrong=requirement_output();wrong['requirements'][0]['source_quote']='A quote that never occurred'
    monkeypatch.setattr('llm.generate_delivery_stage',lambda *args:wrong)
    base=draft[3]+'/'+draft[4]['id']
    client.post(base+'/generate',json={'version':1});process_one_plan()
    p=client.get(base).json();assert p['status']=='Failed' and p['data']['requirements']==[]
    with store() as db: assert db.scalar(select(func.count()).select_from(Task))==0
    monkeypatch.setattr('llm.generate_delivery_stage',lambda *args:requirement_output())
    assert client.post(base+'/generate',json={'version':p['version']}).status_code==200
    process_one_plan();assert client.get(base).json()['status']=='Requirements review'


@pytest.mark.parametrize('bad',['cycle','orphan','unanswered','excluded','assignment'])
def test_bad_technical_output_rejected(client,draft,monkeypatch,bad):
    base,p=requirements_review(client,draft)
    p['data']['questions'][0]['answer']='Paid and shipped'
    p=client.put(base,json={'version':p['version'],'data':p['data']}).json()
    output=task_output()
    if bad=='cycle':output['tasks'][0]['depends_on']=['T2']
    if bad=='orphan':output['tasks'][0]['requirement_keys']=['R2']
    if bad=='unanswered':output['questions']=[{'key':'TQ1','text':'Architecture?','blocking':True,'answer':'Invented'}]
    if bad=='excluded':output['tasks'][0]['remaining_max_minutes']=1
    if bad=='assignment':output['tasks'][0]['assignee_id']='invented-owner'
    monkeypatch.setattr('llm.generate_delivery_stage',lambda *args:output)
    client.post(base+'/approve-requirements',json={'version':p['version'],'acknowledge_assumptions':True})
    process_one_plan();assert client.get(base).json()['status']=='Failed'


def test_missing_coverage_and_changed_context_block_publish(client,draft):
    base,p=technical_review(client,draft)
    p['data']['tasks']=[]
    p=client.put(base,json={'version':p['version'],'data':p['data']}).json()
    assert p['missing_coverage']==['R1']
    assert client.post(base+'/publish',json={'version':p['version'],'acknowledge_assumptions':True}).status_code==422
    client.put(f"/api/projects/{draft[2]['id']}/context",json={'version':0,'data':{'goals':'Changed goals'}})
    assert client.post(base+'/publish',json={'version':p['version'],'acknowledge_assumptions':True}).status_code==409


def test_lease_recovery_and_stale_completion(client,draft,store,monkeypatch):
    base=draft[3]+'/'+draft[4]['id']
    client.post(base+'/generate',json={'version':1})
    with store.begin() as db:
        p=db.get(DeliveryPlan,draft[4]['id']);p.status='Running';p.lease_until=1
    def replaced(*args):
        with store.begin() as db:
            p=db.get(DeliveryPlan,draft[4]['id']);p.version+=1;p.status='Queued';p.lease_until=0
        return requirement_output()
    monkeypatch.setattr('llm.generate_delivery_stage',replaced)
    process_one_plan()
    result=client.get(base).json();assert result['status']=='Queued' and not result['data']['requirements']


def test_removed_member_during_provider_cannot_save(client,draft,store,monkeypatch,account):
    user,w,p,_,_,_=draft
    member=account('contributor@example.com',login=False)
    with store.begin() as db:db.add(Membership(workspace_id=w['id'],user_id=member['id'],role='Member'))
    client.cookies.set(config.SESSION_COOKIE,member['token']);client.headers['X-CSRF-Token']=member['csrf']
    base=draft[3]+'/'+draft[4]['id'];client.post(base+'/generate',json={'version':1})
    def removed(*args):
        with store.begin() as db:db.delete(db.get(Membership,(w['id'],member['id'])))
        return requirement_output()
    monkeypatch.setattr('llm.generate_delivery_stage',removed)
    process_one_plan()
    with store() as db:
        plan=db.get(DeliveryPlan,draft[4]['id']);assert plan.status=='Failed' and not plan.data['requirements']


@pytest.mark.parametrize('role',['Member','Viewer'])
def test_roles_and_scope(client,draft,account,store,role):
    base,p=technical_review(client,draft)
    person=account(role.lower()+'@example.com')
    with store.begin() as db:db.add(Membership(workspace_id=draft[1]['id'],user_id=person['id'],role=role))
    assert client.get(base).status_code==200
    assert client.post(base+'/publish',json={'version':p['version'],'acknowledge_assumptions':True}).status_code==403
    if role=='Viewer': assert client.put(base,json={'version':p['version'],'data':p['data']}).status_code==403
    account('outsider@example.com')
    assert client.get(base).status_code==404
    assert client.get(base+'/history').status_code==404


def test_concurrent_publication_one_result(client,draft,store):
    if store.kw['bind'].dialect.name!='postgresql':pytest.skip('PostgreSQL locks')
    base,p=technical_review(client,draft);user=draft[0]
    def publish(_):
        with TestClient(main.app,base_url=config.APP_URL) as c:
            c.cookies.set(config.SESSION_COOKIE,user['token']);c.headers.update({'Origin':config.APP_URL,'X-CSRF-Token':user['csrf']})
            return c.post(base+'/publish',json={'version':p['version'],'acknowledge_assumptions':True}).status_code
    with ThreadPoolExecutor(max_workers=2) as pool:assert list(pool.map(publish,range(2)))==[200,200]
    with store() as db:assert db.scalar(select(func.count()).select_from(Task))==2


def test_cancellation_discards_inflight_result(client,draft,monkeypatch):
    base=draft[3]+'/'+draft[4]['id']
    client.post(base+'/generate',json={'version':1})
    def cancel(*args):
        p=client.get(base).json()
        assert client.post(base+'/cancel',json={'version':p['version']}).status_code==200
        return requirement_output()
    monkeypatch.setattr('llm.generate_delivery_stage',cancel)
    process_one_plan()
    p=client.get(base).json();assert p['status']=='Failed' and 'Cancelled' in p['error'] and not p['data']['requirements']


def test_concurrent_job_claim_does_not_call_provider_twice(client,draft,store,monkeypatch):
    import threading
    if store.kw['bind'].dialect.name!='postgresql':pytest.skip('PostgreSQL worker claiming')
    base=draft[3]+'/'+draft[4]['id'];client.post(base+'/generate',json={'version':1})
    started,release=threading.Event(),threading.Event();calls=[]
    def generate(*args):
        calls.append(1);started.set();assert release.wait(10);return requirement_output()
    monkeypatch.setattr('llm.generate_delivery_stage',generate)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first=pool.submit(process_one_plan)
        try:
            assert started.wait(10)
            assert process_one_plan() is False
        finally:release.set()
        assert first.result(timeout=15)
    assert len(calls)==1


def test_phase3_context_and_capacity_survive_phase4_upgrade(client,project,store):
    from pathlib import Path
    from alembic import command
    from alembic.config import Config
    from database import ProjectProfile,TeamProfile,CapacityReservation
    user,w,p=project
    client.put(f"/api/projects/{p['id']}/context",json={'version':0,'data':{'goals':'Preserve client context'}})
    client.put(f"/api/workspaces/{w['id']}/planning-team/{user['id']}",json={'version':0,'data':{'weekly_minutes':[480]*5+[0,0],'timezone':'Asia/Kolkata'}})
    client.put(f"/api/workspaces/{w['id']}/reservations/{user['id']}/{p['id']}/2026-12-14",json={'version':0,'minutes':180})
    cfg=Config(str(Path(__file__).resolve().parents[1]/'alembic.ini'))
    with store.kw['bind'].begin() as conn:
        cfg.attributes['connection']=conn;command.downgrade(cfg,'0003_planning');command.upgrade(cfg,'head')
    with store() as db:
        assert db.get(ProjectProfile,p['id']).data['goals']=='Preserve client context'
        assert db.get(TeamProfile,(w['id'],user['id'])).data['weekly_minutes'][0]==480
        from datetime import date
        assert db.get(CapacityReservation,(w['id'],user['id'],p['id'],date(2026,12,14))).minutes==180
