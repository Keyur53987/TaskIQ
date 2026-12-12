"""Native Meet consent and import tests; never contact Google or use real credentials."""
import os
from datetime import datetime,timezone
from urllib.parse import urlparse,parse_qs
from uuid import uuid4
import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select,func
import config
import meet_provider
from database import MeetConsent,MeetConnection,MeetMapping,MeetImport,Meeting,DeliveryPlan,Membership
from routers.meet_intake import process_one_mapping


@pytest.fixture
def meet_setup(client,project,monkeypatch,store):
    key=Fernet.generate_key().decode()
    monkeypatch.setenv('MEET_ENABLED','true');monkeypatch.setenv('INTEGRATION_ENCRYPTION_KEY',key)
    monkeypatch.setenv('MEET_GOOGLE_CLIENT_ID','meet-test-client');monkeypatch.setenv('MEET_GOOGLE_CLIENT_SECRET','test-only-secret')
    monkeypatch.setattr(config,'AI_ENABLED',False)
    user,w,p=project
    with store.begin() as db:
        conn=MeetConnection(workspace_id=w['id'],user_id=user['id'],encrypted_token=meet_provider.cipher().encrypt(b'test-only-refresh').decode(),generation=str(uuid4()))
        db.add(conn)
    return user,w,p


def test_separate_consent_pkce_bound_to_session(client,meet_setup,store):
    user,w,p=meet_setup
    result=client.post(f"/api/workspaces/{w['id']}/meet/connect")
    assert result.status_code==200
    params=parse_qs(urlparse(result.json()['url']).query)
    assert params['client_id']==['meet-test-client']
    assert params['code_challenge_method']==['S256']
    assert params['access_type']==['offline']
    assert meet_provider.SCOPE in params['scope'][0] and 'drive' not in params['scope'][0]
    assert client.get('/api/integrations/meet/callback?state=wrong&code=test').status_code==400
    client.cookies.clear()
    assert client.get('/api/integrations/meet/callback',params={'state':params['state'][0],'code':'test'}).status_code==401


def test_callback_stores_encrypted_refresh_and_consumes_flow(client,meet_setup,store,monkeypatch):
    user,w,p=meet_setup
    response=client.post(f"/api/workspaces/{w['id']}/meet/connect")
    state=parse_qs(urlparse(response.json()['url']).query)['state'][0]
    with store() as db:
        flow=db.scalar(select(MeetConsent));nonce=flow.nonce
        from database import User
        sub=db.get(User,user['id']).google_sub
    class FakeClient:
        def __init__(self,*args,**kwargs):pass
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def post(self,url,**kwargs):
            return httpx.Response(200,request=httpx.Request('POST',url),json={'id_token':'test-id','refresh_token':'new-offline-grant','scope':meet_provider.SCOPE})
    monkeypatch.setattr('routers.meet_intake.httpx.Client',FakeClient)
    monkeypatch.setattr('routers.meet_intake.id_token.verify_oauth2_token',lambda *args:{'sub':sub,'nonce':nonce,'email_verified':True})
    result=client.get('/api/integrations/meet/callback',params={'state':state,'code':'test'},follow_redirects=False)
    assert result.status_code==303 and result.headers['location']=='/?meet_connected=1'
    with store() as db:
        conn=db.get(MeetConnection,(w['id'],user['id']))
        assert 'new-offline-grant' not in conn.encrypted_token
        assert meet_provider.cipher().decrypt(conn.encrypted_token.encode())==b'new-offline-grant'
        assert db.scalar(select(func.count()).select_from(MeetConsent))==0
    assert client.get('/api/integrations/meet/callback',params={'state':state,'code':'test'},follow_redirects=False).status_code==400


def mapping(client,setup):
    user,w,p=setup
    r=client.post(f"/api/projects/{p['id']}/meet-mappings",json={'title':'Client review','meeting_url':'https://meet.google.com/abc-defg-hij','since':datetime.now(timezone.utc).date().isoformat()})
    assert r.status_code==201,r.text
    return r.json()['id']


def test_mapping_no_ambiguous_project_and_strict_host(client,meet_setup):
    _,w,p=meet_setup
    mid=mapping(client,meet_setup)
    other=client.post(f"/api/workspaces/{w['id']}/projects",json={'name':'Other'}).json()
    body={'title':'Other','meeting_url':'abc-defg-hij','since':datetime.now(timezone.utc).date().isoformat()}
    assert client.post(f"/api/projects/{other['id']}/meet-mappings",json=body).status_code==409
    assert client.post(f"/api/projects/{p['id']}/meet-mappings",json={**body,'meeting_url':'https://evil.example/abc-defg-hij'}).status_code==422


def test_import_once_creates_source_and_draft_without_ai(client,meet_setup,store,monkeypatch):
    user,w,p=meet_setup;mid=mapping(client,meet_setup)
    source='[2026-12-12T10:00:00Z] Speaker: Customers should track their orders.'
    monkeypatch.setattr('meet_provider.refresh',lambda token:'test-only-access')
    observed=[]
    def fetch(*args):
        observed.append(args[-1]);return {'name':'conferenceRecords/c1/transcripts/t1','source':source,'day':datetime.now(timezone.utc).date()}
    monkeypatch.setattr('meet_provider.next_transcript',fetch)
    assert process_one_mapping()
    with store.begin() as db:
        assert db.scalar(select(func.count()).select_from(Meeting))==1
        plan=db.scalar(select(DeliveryPlan));assert plan.status=='Draft' and plan.source_text==source
        db.get(MeetMapping,mid).next_sync=0
    assert process_one_mapping()
    with store() as db:
        assert db.scalar(select(func.count()).select_from(Meeting))==1
        assert db.scalar(select(func.count()).select_from(DeliveryPlan))==1
        assert db.scalar(select(func.count()).select_from(MeetImport))==1
    assert 'conferenceRecords/c1/transcripts/t1' in observed[-1]
    status=client.get(f"/api/workspaces/{w['id']}/meet").json()
    assert 'test-only' not in str(status) and status['connected']


def test_stop_while_fetching_discards_result(client,meet_setup,store,monkeypatch):
    _,w,p=meet_setup;mid=mapping(client,meet_setup)
    monkeypatch.setattr('meet_provider.refresh',lambda token:'test-only-access')
    def fetch(*args):
        with store.begin() as db:
            m=db.get(MeetMapping,mid);m.active=0;m.lease_until=0;m.status='Stopped'
        return {'name':'conferenceRecords/c1/transcripts/t1','source':'Customers should track orders.','day':datetime.now(timezone.utc).date()}
    monkeypatch.setattr('meet_provider.next_transcript',fetch)
    process_one_mapping()
    with store() as db:
        assert db.scalar(select(func.count()).select_from(Meeting))==0
        assert db.get(MeetMapping,mid).status=='Stopped'


def test_disconnected_generation_cannot_save(client,meet_setup,store,monkeypatch):
    user,w,p=meet_setup;mid=mapping(client,meet_setup)
    monkeypatch.setattr('meet_provider.refresh',lambda token:'test-only-access')
    def fetch(*args):
        with store.begin() as db:db.delete(db.get(MeetConnection,(w['id'],user['id'])))
        return {'name':'conferenceRecords/c1/transcripts/t1','source':'Customers should track orders.','day':datetime.now(timezone.utc).date()}
    monkeypatch.setattr('meet_provider.next_transcript',fetch)
    process_one_mapping()
    with store() as db:assert db.scalar(select(func.count()).select_from(Meeting))==0


def test_oversized_source_rejected_without_partial_import(client,meet_setup,store,monkeypatch):
    mid=mapping(client,meet_setup)
    monkeypatch.setattr('meet_provider.refresh',lambda token:'test-only-access')
    monkeypatch.setattr('meet_provider.next_transcript',lambda *args:{'name':'conferenceRecords/c1/transcripts/t1','source':'x'*100001,'day':datetime.now(timezone.utc).date()})
    process_one_mapping()
    with store() as db:
        assert db.scalar(select(func.count()).select_from(Meeting))==0
        assert db.get(MeetMapping,mid).status=='Needs attention'


def test_provider_pagination_and_fixed_host(monkeypatch):
    calls=[]
    def fake(request):
        calls.append(str(request.url));assert request.url.host=='meet.googleapis.com'
        if request.url.path=='/v2/conferenceRecords':return httpx.Response(200,json={'conferenceRecords':[{'name':'conferenceRecords/c1','startTime':'2026-12-12T10:00:00Z','endTime':'2026-12-12T11:00:00Z'}]})
        if request.url.path.endswith('/transcripts'):return httpx.Response(200,json={'transcripts':[{'name':'conferenceRecords/c1/transcripts/t1','state':'FILE_GENERATED'}]})
        if 'pageToken' not in request.url.params:return httpx.Response(200,json={'transcriptEntries':[{'text':'Customers want tracking','participant':'p1'}],'nextPageToken':'next'})
        return httpx.Response(200,json={'transcriptEntries':[{'text':'Include delivery status','participant':'p2'}]})
    original=httpx.Client
    monkeypatch.setattr(meet_provider.httpx,'Client',lambda **kwargs:original(transport=httpx.MockTransport(fake),**kwargs))
    result=meet_provider.next_transcript('test-access','abc-defg-hij',1,set())
    assert 'Customers want tracking' in result['source'] and 'Include delivery status' in result['source']
    assert len(calls)==4


def test_viewer_and_foreign_workspace_cannot_connect(client,meet_setup,account,store):
    _,w,p=meet_setup
    person=account('viewer@example.com')
    with store.begin() as db:db.add(Membership(workspace_id=w['id'],user_id=person['id'],role='Viewer'))
    assert client.post(f"/api/workspaces/{w['id']}/meet/connect").status_code==403
    account('outside@example.com')
    assert client.get(f"/api/workspaces/{w['id']}/meet").status_code==404


def test_callback_rejects_another_google_identity(client,meet_setup,store,monkeypatch):
    user,w,p=meet_setup
    response=client.post(f"/api/workspaces/{w['id']}/meet/connect")
    state=parse_qs(urlparse(response.json()['url']).query)['state'][0]
    with store() as db:nonce=db.scalar(select(MeetConsent)).nonce
    class FakeClient:
        def __init__(self,*args,**kwargs):pass
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def post(self,url,**kwargs):return httpx.Response(200,request=httpx.Request('POST',url),json={'id_token':'test','refresh_token':'wrong-account-token','scope':meet_provider.SCOPE})
    monkeypatch.setattr('routers.meet_intake.httpx.Client',FakeClient)
    monkeypatch.setattr('routers.meet_intake.id_token.verify_oauth2_token',lambda *args:{'sub':'another-user','nonce':nonce,'email_verified':True})
    result=client.get('/api/integrations/meet/callback',params={'state':state,'code':'test'},follow_redirects=False)
    assert result.headers['location']=='/?meet_error=1'
    with store() as db:
        assert meet_provider.cipher().decrypt(db.get(MeetConnection,(w['id'],user['id'])).encrypted_token.encode())==b'test-only-refresh'


def test_disconnect_cancels_inflight_oauth_completion(client,meet_setup,store,monkeypatch):
    user,w,p=meet_setup
    response=client.post(f"/api/workspaces/{w['id']}/meet/connect")
    state=parse_qs(urlparse(response.json()['url']).query)['state'][0]
    with store() as db:
        flow=db.scalar(select(MeetConsent));nonce=flow.nonce
        from database import User
        sub=db.get(User,user['id']).google_sub
    class FakeClient:
        def __init__(self,*args,**kwargs):pass
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def post(self,url,**kwargs):
            if url.endswith('/token'):
                assert client.post(f"/api/workspaces/{w['id']}/meet/disconnect").status_code==204
                return httpx.Response(200,request=httpx.Request('POST',url),json={'id_token':'test','refresh_token':'late-grant','scope':meet_provider.SCOPE})
            return httpx.Response(200,request=httpx.Request('POST',url))
    monkeypatch.setattr('routers.meet_intake.httpx.Client',FakeClient)
    monkeypatch.setattr('routers.meet_intake.id_token.verify_oauth2_token',lambda *args:{'sub':sub,'nonce':nonce,'email_verified':True})
    result=client.get('/api/integrations/meet/callback',params={'state':state,'code':'test'},follow_redirects=False)
    assert result.headers['location']=='/?meet_error=1'
    with store() as db:assert db.get(MeetConnection,(w['id'],user['id'])) is None


def test_replaced_poll_claim_cannot_save(client,meet_setup,store,monkeypatch):
    _,w,p=meet_setup;mid=mapping(client,meet_setup)
    monkeypatch.setattr('meet_provider.refresh',lambda token:'test-only-access')
    def fetch(*args):
        with store.begin() as db:
            m=db.get(MeetMapping,mid);m.claim_id=str(uuid4())
        return {'name':'conferenceRecords/c1/transcripts/t1','source':'Customers should track orders.','day':datetime.now(timezone.utc).date()}
    monkeypatch.setattr('meet_provider.next_transcript',fetch)
    process_one_mapping()
    with store() as db:assert db.scalar(select(func.count()).select_from(Meeting))==0
