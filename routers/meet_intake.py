"""Separate Google Meet consent, explicit project mapping and durable polling."""
import base64
import hashlib
import logging
import os
import re
import secrets
from datetime import date, datetime, timezone
from urllib.parse import urlencode, urlparse
from uuid import UUID, uuid4, uuid5, NAMESPACE_URL
import httpx
import requests
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from google.oauth2 import id_token
from pydantic import Field
from sqlalchemy import select, delete, func, update
from sqlalchemy.orm import Session
import config
import database
import meet_provider as provider
from database import (get_db, MeetConsent, MeetConnection, MeetMapping, MeetImport, Meeting, Project, Membership,
                      DeliveryPlan, Workspace)
from security import Identity, identity, membership, project_access, mutation_limit, digest, now
from routers.auth import BoundedGoogleRequest
from routers.planning import Strict
from routers.delivery import snapshot, audit
from delivery_schema import PlanData

router=APIRouter(prefix='/api',tags=['Google Meet intake'])
logger=logging.getLogger(__name__)


class MappingBody(Strict):
    meeting_url: str=Field(max_length=200)
    title: str=Field(min_length=1,max_length=120,pattern=r'\S')
    since: date


def configured():
    if not provider.enabled():
        raise HTTPException(503,'Google Meet connection is not configured on this installation')
    try: provider.cipher()
    except Exception: raise HTTPException(503,'Google Meet credential storage is not configured')


@router.get('/workspaces/{workspace_id}/meet')
def status(workspace_id:str,auth:Identity=Depends(identity),db:Session=Depends(get_db)):
    membership(db,workspace_id,auth.user.id)
    connected=db.scalar(select(MeetConnection.user_id).where(MeetConnection.workspace_id==workspace_id,MeetConnection.user_id==auth.user.id))
    return {'enabled':provider.enabled(),'connected':bool(connected),
        'mappings':[{'id':m.id,'project_id':m.project_id,'title':m.title,'meeting_code':m.meeting_code,'active':bool(m.active),
                     'status':m.status,'error':m.error,'owner_id':m.user_id,'next_sync':m.next_sync}
                    for m in db.scalars(select(MeetMapping).where(MeetMapping.workspace_id==workspace_id).order_by(MeetMapping.created_at.desc()).limit(100))]}


@router.post('/workspaces/{workspace_id}/meet/connect')
def connect(workspace_id:str,auth:Identity=Depends(identity),db:Session=Depends(get_db)):
    configured(); mutation_limit(db,auth.user.id)
    membership(db,workspace_id,auth.user.id,{'Admin','Member'},lock=True)
    state,nonce,verifier=(secrets.token_urlsafe(32) for _ in range(3))
    db.execute(delete(MeetConsent).where(MeetConsent.user_id==auth.user.id))
    db.add(MeetConsent(state_hash=digest(state),session_hash=auth.session.token_hash,workspace_id=workspace_id,user_id=auth.user.id,
        nonce=nonce,verifier=verifier,expires_at=now()+600)); db.commit()
    params={'client_id':os.environ['MEET_GOOGLE_CLIENT_ID'],'redirect_uri':config.APP_URL+'/api/integrations/meet/callback',
        'response_type':'code','scope':'openid email '+provider.SCOPE,'access_type':'offline','prompt':'consent select_account',
        'state':state,'nonce':nonce,'code_challenge':base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('='),'code_challenge_method':'S256'}
    return {'url':'https://accounts.google.com/o/oauth2/v2/auth?'+urlencode(params)}


@router.get('/integrations/meet/callback')
def callback(request:Request,state:str='',code:str='',error:str='',auth:Identity=Depends(identity),db:Session=Depends(get_db)):
    configured()
    flow=db.get(MeetConsent,digest(state)) if state and len(state)<=256 else None
    if not flow or flow.consumed or flow.expires_at<=now() or flow.user_id!=auth.user.id or flow.session_hash!=auth.session.token_hash:
        raise HTTPException(400,'Meet consent expired or does not match this signed-in session')
    consumed=db.execute(update(MeetConsent).where(MeetConsent.state_hash==flow.state_hash,MeetConsent.consumed==0).values(consumed=1)).rowcount
    db.commit()
    if not consumed or error or not code or len(code)>4096:
        return RedirectResponse('/?meet_error=1',status_code=303)
    try:
        with httpx.Client(timeout=15,follow_redirects=False) as client:
            result=client.post('https://oauth2.googleapis.com/token',data={'client_id':os.environ['MEET_GOOGLE_CLIENT_ID'],
                'client_secret':os.environ['MEET_GOOGLE_CLIENT_SECRET'],'code':code,'code_verifier':flow.verifier,
                'grant_type':'authorization_code','redirect_uri':config.APP_URL+'/api/integrations/meet/callback'})
            result.raise_for_status(); tokens=result.json()
        with requests.Session() as transport:
            claims=id_token.verify_oauth2_token(tokens['id_token'],BoundedGoogleRequest(session=transport),os.environ['MEET_GOOGLE_CLIENT_ID'])
        if claims.get('sub')!=auth.user.google_sub or claims.get('nonce')!=flow.nonce or claims.get('email_verified') is not True:
            raise ValueError('Identity mismatch')
        if provider.SCOPE not in tokens.get('scope','').split() or not tokens.get('refresh_token'):
            raise ValueError('Missing permission or offline grant')
        membership(db,flow.workspace_id,auth.user.id,{'Admin','Member'},lock=True)
        current=db.scalar(select(MeetConsent).where(MeetConsent.state_hash==flow.state_hash).with_for_update().execution_options(populate_existing=True))
        if not current or current.expires_at<=now() or not current.consumed:
            raise ValueError('Consent was cancelled or replaced')
        row=db.get(MeetConnection,(flow.workspace_id,auth.user.id))
        if row is None:
            row=MeetConnection(workspace_id=flow.workspace_id,user_id=auth.user.id); db.add(row)
        row.encrypted_token=provider.cipher().encrypt(tokens['refresh_token'].encode()).decode(); row.generation=str(uuid4())
        db.delete(current)
        db.commit()
    except Exception:
        db.rollback(); logger.warning('Meet consent failed')
        return RedirectResponse('/?meet_error=1',status_code=303)
    return RedirectResponse('/?meet_connected=1',status_code=303)


@router.post('/workspaces/{workspace_id}/meet/disconnect',status_code=204)
def disconnect(workspace_id:str,auth:Identity=Depends(identity),db:Session=Depends(get_db)):
    mutation_limit(db,auth.user.id); membership(db,workspace_id,auth.user.id,lock=True)
    row=db.get(MeetConnection,(workspace_id,auth.user.id))
    encrypted=row.encrypted_token if row else None
    if row: db.delete(row)
    db.execute(delete(MeetConsent).where(MeetConsent.workspace_id==workspace_id,MeetConsent.user_id==auth.user.id))
    for mapping in db.scalars(select(MeetMapping).where(MeetMapping.workspace_id==workspace_id,MeetMapping.user_id==auth.user.id)):
        mapping.active=0; mapping.status='Disconnected'; mapping.lease_until=0; mapping.claim_id=''
    db.commit()
    # Local revocation is immediate even if Google's revocation endpoint is unavailable.
    if encrypted:
        try:
            token=provider.cipher().decrypt(encrypted.encode()).decode()
            with httpx.Client(timeout=10,follow_redirects=False) as client:
                client.post('https://oauth2.googleapis.com/revoke',data={'token':token})
        except Exception: logger.warning('Meet remote revocation unavailable')


@router.post('/projects/{project_id}/meet-mappings',status_code=201)
def map_meeting(project_id:str,body:MappingBody,auth:Identity=Depends(identity),db:Session=Depends(get_db)):
    configured(); mutation_limit(db,auth.user.id)
    project,_=project_access(db,project_id,auth.user.id,write=True)
    membership(db,project.workspace_id,auth.user.id,{'Admin','Member'},lock=True)
    value=body.meeting_url.strip()
    if value.startswith('https://'):
        parsed=urlparse(value)
        if parsed.netloc!='meet.google.com':
            raise HTTPException(422,'Use a Google Meet link')
        value=parsed.path.strip('/')
    match=re.fullmatch(r'([a-z]{3}-[a-z]{4}-[a-z]{3})',value)
    if not match:
        raise HTTPException(422,'Use a Google Meet link or abc-defg-hij meeting code')
    if not 0<=(datetime.now(timezone.utc).date()-body.since).days<=29:
        raise HTTPException(422,'Choose an import start date within the last 30 days')
    if not db.get(MeetConnection,(project.workspace_id,auth.user.id)):
        raise HTTPException(422,'Connect your Google Meet account first')
    code=match[1]
    row=db.scalar(select(MeetMapping).where(MeetMapping.workspace_id==project.workspace_id,MeetMapping.meeting_code==code))
    if row:
        if row.project_id!=project_id or row.user_id!=auth.user.id:
            raise HTTPException(409,'This meeting link already belongs to another project or owner in the workspace. Use a separate Meet link; existing mappings are not reassigned automatically.')
        row.active=1; row.next_sync=0; row.error=''; row.status='Waiting'
    else:
        if db.scalar(select(func.count()).select_from(MeetMapping).where(MeetMapping.workspace_id==project.workspace_id))>=100:
            raise HTTPException(409,'Meeting mapping limit reached (100 per workspace)')
        row=MeetMapping(workspace_id=project.workspace_id,user_id=auth.user.id,project_id=project_id,meeting_code=code,title=body.title,
            created_at=int(datetime.combine(body.since,datetime.min.time(),tzinfo=timezone.utc).timestamp()),active=1,next_sync=0,lease_until=0,status='Waiting',error='')
        db.add(row)
    db.commit()
    return {'id':row.id,'status':row.status}


@router.post('/workspaces/{workspace_id}/meet-mappings/{mapping_id}/stop',status_code=204)
def stop_mapping(workspace_id:str,mapping_id:str,auth:Identity=Depends(identity),db:Session=Depends(get_db)):
    mutation_limit(db,auth.user.id); member=membership(db,workspace_id,auth.user.id,{'Admin','Member'},lock=True)
    row=db.scalar(select(MeetMapping).where(MeetMapping.id==mapping_id,MeetMapping.workspace_id==workspace_id))
    if not row: raise HTTPException(404,'Meeting mapping not found')
    if row.user_id!=auth.user.id and member.role!='Admin': raise HTTPException(403,'Only its owner or Admin may stop this mapping')
    row.active=0; row.status='Stopped'; row.lease_until=0; row.claim_id=''; db.commit()


def process_one_mapping():
    if not provider.enabled(): return False
    with database.SessionLocal() as db:
        candidate=db.scalar(select(MeetMapping).where(MeetMapping.active==1,MeetMapping.next_sync<=now(),MeetMapping.lease_until<now()).order_by(MeetMapping.next_sync).limit(1))
        if not candidate: return False
        wid,mid=candidate.workspace_id,candidate.id
        db.execute(select(Workspace).where(Workspace.id==wid).with_for_update()).scalar_one()
        m=db.get(MeetMapping,mid,populate_existing=True)
        if not m or not m.active or m.lease_until>=now(): return True
        conn=db.get(MeetConnection,(wid,m.user_id))
        member=db.get(Membership,(wid,m.user_id))
        if not conn or not member or member.role not in ('Admin','Member'):
            m.active=0; m.status='Disconnected'; db.commit(); return True
        token,generation=conn.encrypted_token,conn.generation
        m.lease_until=now()+600; m.claim_id=str(uuid4()); claim=m.claim_id; m.status='Syncing'
        mapping=dict(id=m.id,workspace_id=wid,user_id=m.user_id,project_id=m.project_id,meeting_code=m.meeting_code,title=m.title,created_at=m.created_at)
        seen=set(db.scalars(select(MeetImport.transcript_name).where(MeetImport.mapping_id==mid)))
        db.commit()
        try:
            access=provider.refresh(token)
            transcript=provider.next_transcript(access,mapping['meeting_code'],mapping['created_at'],seen)
            db.execute(select(Workspace).where(Workspace.id==wid).with_for_update()).scalar_one()
            m=db.get(MeetMapping,mid,populate_existing=True); conn=db.get(MeetConnection,(wid,mapping['user_id']),populate_existing=True)
            member=db.get(Membership,(wid,mapping['user_id']),populate_existing=True)
            if not m or not m.active or m.claim_id!=claim or not conn or conn.generation!=generation or not member or member.role not in ('Admin','Member'):
                return True
            if transcript and not db.get(MeetImport,(mid,transcript['name'])):
                total=db.scalar(select(func.count()).select_from(Meeting).join(Project).where(Project.workspace_id==wid))
                project_total=db.scalar(select(func.count()).select_from(Meeting).where(Meeting.project_id==m.project_id))
                if total>=500 or project_total>=200:
                    raise ValueError('Meeting retention limit reached')
                source=transcript['source']
                if not 10<=len(source)<=100000 or '\x00' in source: raise ValueError('Invalid source size')
                source_id=str(uuid5(NAMESPACE_URL,f"{wid}:{transcript['name']}"))
                existing=db.get(Meeting,source_id)
                if existing and (existing.project_id!=m.project_id or existing.source_text!=source):
                    raise ValueError('Transcript attribution changed')
                if not existing:
                    meeting=Meeting(id=source_id,project_id=m.project_id,title=(m.title+' · '+transcript['day'].isoformat())[:160],meeting_date=transcript['day'],timezone='UTC',
                        source_type='transcript',source_filename='',source_text=source,created_by=m.user_id,created_at=now(),request_id=source_id,input_hash=digest(source))
                    db.add(meeting); db.flush()
                    if db.scalar(select(func.count()).select_from(DeliveryPlan).where(DeliveryPlan.project_id==m.project_id))>=100:
                        raise ValueError('Plan retention limit reached')
                    p=DeliveryPlan(id=str(uuid4()),project_id=m.project_id,meeting_id=source_id,created_by=m.user_id,job_actor_id=m.user_id,title=meeting.title,source_text=source,
                        context=snapshot(db,m.project_id,[]),data=PlanData().model_dump(),status='Queued' if config.AI_ENABLED else 'Draft',stage='requirements',
                        version=1,attempt=0,lease_until=0,created_at=now(),updated_at=now(),error='')
                    db.add(p); db.flush(); audit(db,p,m.user_id)
                db.add(MeetImport(mapping_id=mid,transcript_name=transcript['name'],meeting_id=source_id,content_hash=digest(source)))
                m.status='Imported'; m.next_sync=now()+15
            else:
                m.status='Waiting'; m.next_sync=now()+300
            m.error=''; m.lease_until=0; db.commit()
        except Exception as error:
            db.rollback()
            db.execute(select(Workspace).where(Workspace.id==wid).with_for_update()).scalar_one()
            m=db.get(MeetMapping,mid,populate_existing=True)
            if m and m.active and m.claim_id==claim:
                m.status='Needs attention'; m.error='Transcript unavailable, permission expired, or import exceeded a processing/retention limit. Check the connection and meeting transcript settings.'
                known_errors={
                    'Transcript exceeds the current 100,000-character planning limit':'Transcript exceeds 100,000 characters. Nothing was imported; ask the operator to handle this source.',
                    'Meeting retention limit reached':'Meeting retention limit reached. Ask the operator to review retention before importing more sources.',
                    'Plan retention limit reached':'Project plan limit reached. Ask the operator to review retained plans.',
                    'Transcript attribution changed':'This transcript conflicts with an existing retained source. Nothing was overwritten.',
                }
                if str(error) in known_errors:m.error=known_errors[str(error)]
                if isinstance(error,httpx.HTTPStatusError) and error.response.status_code in (401,403):
                    m.error='Google denied transcript access. Check meeting/account permissions and reconnect Google Meet if its grant expired.'
                m.next_sync=now()+900; m.lease_until=0; db.commit()
            logger.warning('Meet intake did not complete')
    return True
