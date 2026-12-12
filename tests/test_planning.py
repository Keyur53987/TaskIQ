"""Phase 3 behavior through the authenticated API and migrated database."""
import uuid
from datetime import date
import pytest
from database import Membership, TeamProfile, CapacityReservation


def paths(project):
    user, workspace, p = project
    return user, f"/api/workspaces/{workspace['id']}", f"/api/projects/{p['id']}"


def profile(**extra):
    return {"delivery_role": "Frontend SDE", "skills": ["React"], "timezone": "Asia/Kolkata", "weekly_minutes": [480]*5+[0,0], **extra}


def test_context_version_and_strict_input(client, project):
    _, _, p = paths(project)
    assert client.get(p+'/context').json()['version'] == 0
    result = client.put(p+'/context', json={"version":0,"data":{"client":"Acme","goals":"Order tracking","milestones":[{"title":"Pilot","target_date":"2026-12-18"}]}})
    assert result.status_code == 200, result.text
    assert result.json()['version'] == 1
    assert client.put(p+'/context',json={"version":0,"data":{}}).status_code == 409
    assert client.put(p+'/context',json={"version":1,"data":{"secret":1}}).status_code == 422
    assert client.get(p+'/context').json()['data']['client'] == 'Acme'


def test_requirement_graph_and_source_scope(client, project, account):
    _, _, p = paths(project)
    a,b = str(uuid.uuid4()),str(uuid.uuid4())
    def save(rid, version, deps):
        return client.put(p+'/requirements/'+rid,json={"version":version,"data":{"title":"Feature","outcome":"Customers can view orders","depends_on":deps}})
    assert save(a,0,[]).status_code == 200
    assert save(b,0,[a]).status_code == 200
    assert save(a,1,[b]).status_code == 422
    assert save(a,1,[a]).status_code == 422
    assert save(a,1,[str(uuid.uuid4())]).status_code == 422
    assert len(client.get(p+'/requirements').json()) == 2
    assert client.put(p+'/requirements/'+a,json={"version":1,"data":{"title":"A","outcome":"B","source_meeting_id":str(uuid.uuid4())}}).status_code == 422
    assert save(a,0,[]).status_code == 409
    foreign = client.post('/api/workspaces',json={"name":"Other"}).json()
    other = client.post(f"/api/workspaces/{foreign['id']}/projects",json={"name":"Other"}).json()
    assert client.put(f"/api/projects/{other['id']}/requirements/{a}",json={"version":0,"data":{"title":"A","outcome":"B"}}).status_code == 404


def test_calendar_capacity_cross_project_leave_and_overbooking(client, project):
    user,w,p = paths(project)
    pid=project[2]['id']
    assert client.get(w+'/capacity?start=2026-12-14&end=2026-12-15').json()['members'][0]['calendar_minutes'] is None
    body={"version":0,"data":profile(time_off=['2026-12-15'])}
    assert client.put(w+'/planning-team/'+user['id'],json=body).status_code == 200
    other=client.post(w+'/projects',json={"name":"Other delivery"}).json()
    url=w+f"/reservations/{user['id']}/{pid}/2026-12-14"
    assert client.put(url,json={"version":0,"minutes":360}).status_code == 200
    assert client.put(w+f"/reservations/{user['id']}/{other['id']}/2026-12-14",json={"version":0,"minutes":240}).status_code == 200
    assert client.put(w+f"/reservations/{user['id']}/{pid}/2026-12-15",json={"version":0,"minutes":60}).status_code == 200
    result=client.get(w+'/capacity?start=2026-12-14&end=2026-12-15').json()['members'][0]
    assert result['calendar_minutes'] == 480
    assert result['reserved_minutes'] == 660
    assert result['daily'][0]['unreserved_minutes'] == -120
    assert result['daily'][1]['time_off'] and result['daily'][1]['unreserved_minutes'] == -60
    assert len(result['reservations']) == 3
    assert client.put(url,json={"version":0,"minutes":60}).status_code == 409
    assert client.put(url,json={"version":1,"minutes":0}).status_code == 200
    assert client.put(url,json={"version":0,"minutes":60}).status_code == 409
    assert client.get(w+'/capacity?start=2026-12-15&end=2026-12-14').status_code == 422
    assert client.get(w+'/capacity?start=2026-01-01&end=2026-12-14').status_code == 422


def test_estimates_unknown_done_dependency_and_staleness(client, project, store):
    user,w,p = paths(project)
    a=client.post(p+'/tasks',json={"description":"Frontend","assignee_id":user['id']}).json()
    b=client.post(p+'/tasks',json={"description":"Backend"}).json()
    def estimate(tid,v,deps):
        return client.put(p+f'/estimates/{tid}',json={"version":v,"data":{"remaining_min_minutes":120,"remaining_max_minutes":240,"depends_on":deps}})
    cap=lambda:client.get(w+'/capacity?start=2026-12-14&end=2026-12-14').json()
    assert cap()['members'][0]['unknown_estimate_tasks']==1 and cap()['unassigned_tasks']==1
    assert estimate(a['id'],0,[b['id']]).status_code == 200
    assert estimate(b['id'],0,[a['id']]).status_code == 422
    assert estimate(a['id'],0,[]).status_code == 409
    assert estimate(b['id'],0,[]).status_code == 200
    assert client.put(p+f"/estimates/{a['id']}",json={"version":1,"data":{"remaining_min_minutes":240,"remaining_max_minutes":120}}).status_code == 422
    from database import WorkEstimate
    with store.begin() as db:
        db.get(WorkEstimate,a['id']).updated_at=1
    assert cap()['members'][0]['stale_estimates']
    assert cap()['members'][0]['unknown_estimate_tasks']==0
    assert client.put(p+f"/tasks/{a['id']}",json={"status":"Done"}).status_code==200
    assert cap()['members'][0]['unfinished_tasks']==0
    # Historical dependency IDs do not become usable references after deletion.
    assert client.delete(p+f"/tasks/{b['id']}").status_code==409
    assert estimate(a['id'],1,[]).status_code==200
    assert client.delete(p+f"/tasks/{b['id']}").status_code==204
    assert estimate(a['id'],2,[b['id']]).status_code==422


@pytest.mark.parametrize('role',['Member','Viewer'])
def test_planning_roles_and_removed_member_cleanup(client, project, account, store, role):
    admin,w,p=paths(project); wid=project[1]['id']
    teammate=account('teammate@example.com',login=False)
    with store.begin() as db:
        db.add(Membership(workspace_id=wid,user_id=teammate['id'],role=role))
    assert client.put(w+'/planning-team/'+teammate['id'],json={"version":0,"data":profile()}).status_code==200
    client.cookies.set('taskiq_session',teammate['token']); client.headers['X-CSRF-Token']=teammate['csrf']
    assert client.get(w+'/planning-team').status_code==200
    assert client.get(p+'/requirements').status_code==200
    expected=200 if role=='Member' else 403
    assert client.put(w+'/planning-team/'+teammate['id'],json={"version":1,"data":profile()}).status_code==expected
    assert client.put(w+'/planning-team/'+admin['id'],json={"version":0,"data":profile()}).status_code==403
    assert client.put(p+'/context',json={"version":0,"data":{}}).status_code==expected
    assert client.put(w+f"/reservations/{teammate['id']}/{project[2]['id']}/2026-12-14",json={"version":0,"minutes":60}).status_code==403
    client.cookies.set('taskiq_session',admin['token']); client.headers['X-CSRF-Token']=admin['csrf']
    assert client.delete(w+'/members/'+teammate['id']).status_code==204
    with store() as db:
        assert db.get(TeamProfile,(wid,teammate['id'])) is None
    client.cookies.set('taskiq_session',teammate['token']); client.headers['X-CSRF-Token']=teammate['csrf']
    assert client.get(w+'/capacity?start=2026-12-14&end=2026-12-14').status_code==404


def test_foreign_workspace_isolation(client, project, account):
    _,w,p=paths(project)
    account('outsider@example.com')
    assert client.get(p+'/context').status_code==404
    assert client.get(p+'/requirements').status_code==404
    assert client.get(p+'/estimates').status_code==404
    assert client.get(w+'/planning-team').status_code==404
    assert client.get(w+'/capacity?start=2026-12-14&end=2026-12-14').status_code==404
    assert client.put(p+'/context',json={"version":0,"data":{}}).status_code==404


@pytest.mark.parametrize('changes',[
    {'weekly_minutes':[480]*6}, {'weekly_minutes':[1441]*7}, {'weekly_minutes':[-1]*7},
    {'timezone':'Not/AZone'}, {'time_off':['invalid']}, {'weekly_minutes':[True]*7},
])
def test_invalid_calendar(client,project,changes):
    user,w,_=paths(project)
    assert client.put(w+'/planning-team/'+user['id'],json={'version':0,'data':profile(**changes)}).status_code==422


def test_phase2_evidence_survives_phase3_migration(client, meeting, store):
    from pathlib import Path
    from alembic import command
    from alembic.config import Config
    from database import Meeting, TaskProposal, Task
    user,workspace,p,m=meeting
    base=f"/api/projects/{p['id']}/meetings/{m['id']}"
    proposal=client.post(base+'/proposals',json={'request_id':str(uuid.uuid4()),'description':'Update guide','source_quote':'Aman will update the guide by Friday.'}).json()
    reviewed=client.post(base+f"/proposals/{proposal['id']}/review",json={'version':proposal['version'],'action':'accept'})
    assert reviewed.status_code==200,reviewed.text
    cfg=Config(str(Path(__file__).resolve().parents[1]/'alembic.ini'))
    with store.kw['bind'].begin() as conn:
        cfg.attributes['connection']=conn
        command.downgrade(cfg,'0002_meetings')
        command.upgrade(cfg,'head')
    with store() as db:
        assert db.get(Meeting,m['id']).source_text.startswith('🚀')
        assert db.get(TaskProposal,proposal['id']).status=='Accepted'
        from sqlalchemy import select
        task=db.scalar(select(Task).where(Task.source_proposal_id==proposal['id']))
        assert task.description=='Update guide' and task.source_proposal_id==proposal['id']


def test_capacity_known_effort_not_double_subtracted(client,project):
    user,w,p=paths(project)
    client.put(w+'/planning-team/'+user['id'],json={'version':0,'data':profile()})
    t=client.post(p+'/tasks',json={'description':'Feature','assignee_id':user['id']}).json()
    client.put(p+f"/estimates/{t['id']}",json={'version':0,'data':{'remaining_min_minutes':120,'remaining_max_minutes':180}})
    client.put(w+f"/reservations/{user['id']}/{project[2]['id']}/2026-12-14",json={'version':0,'minutes':180})
    m=client.get(w+'/capacity?start=2026-12-14&end=2026-12-14').json()['members'][0]
    assert m['daily'][0]['unreserved_minutes']==300
    assert m['project_workload'][0]['remaining_max_minutes']==180
    assert m['project_workload'][0]['unknown_estimate_tasks']==0


@pytest.mark.parametrize('target',['calendar','reservation'])
def test_concurrent_calendar_edits_one_version_wins(client,project,store,target):
    import concurrent.futures
    from fastapi.testclient import TestClient
    import main,config
    if store.kw['bind'].dialect.name!='postgresql':
        pytest.skip('PostgreSQL row lock behavior')
    user,w,_=paths(project)
    if target=='reservation':
        assert client.put(w+'/planning-team/'+user['id'],json={'version':0,'data':profile()}).status_code==200
    def save(value):
        with TestClient(main.app,base_url=config.APP_URL) as c:
            c.cookies.set(config.SESSION_COOKIE,user['token'])
            c.headers.update({'Origin':config.APP_URL,'X-CSRF-Token':user['csrf']})
            if target=='calendar':
                return c.put(w+'/planning-team/'+user['id'],json={'version':0,'data':profile(delivery_role=value)}).status_code
            return c.put(w+f"/reservations/{user['id']}/{project[2]['id']}/2026-12-14",json={'version':0,'minutes':60}).status_code
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(save,['Frontend','Backend']))
    assert sorted(results)==[200,409]
