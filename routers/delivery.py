"""Versioned, staged delivery planning and atomic publication. Jobs run off-request."""
import json
import logging
import httpx
from google.genai.errors import APIError
from pydantic import ValidationError
from uuid import UUID, uuid4
from fastapi import APIRouter, Depends, HTTPException, Path
from pydantic import Field
from sqlalchemy import select, func
from sqlalchemy.orm import Session, load_only
import config
import database
import llm
from database import (get_db, DeliveryPlan, PlanRevision, Project, ProjectProfile, Requirement, Task,
                      WorkEstimate, Meeting, Membership, Workspace)
from security import Identity, identity, membership, project_access, mutation_limit, now, digest
from routers.tasks import writable, ai_slot, ai_budget
from routers.planning import Strict, version_check
from delivery_schema import PlanData, RequirementsOutput, TechnicalOutput, validate_plan, coverage

router=APIRouter(prefix='/api/projects/{project_id}/plans',tags=['delivery plans'])
logger=logging.getLogger(__name__)


def generation_failure(error):
    """Return fixed messages only; provider errors may contain keys and inputs."""
    if isinstance(error, APIError):
        code = error.code
        if code in (401, 403):
            return 'provider_credentials', 'The AI provider rejected the configured credential or its permissions. Ask the operator to check the Gemini API key and project access.'
        if code == 404:
            return 'provider_model', 'The configured AI model is unavailable to this project. Ask the operator to check GEMINI_MODEL and model access.'
        if code == 429:
            return 'provider_quota', 'The AI provider quota or rate limit was reached. Check project quota before retrying; no tasks were published.'
        if code == 400:
            return 'provider_request', 'The AI provider rejected the request. Ask the operator to check model and structured-output compatibility.'
        return 'provider_unavailable', 'The AI provider is temporarily unavailable. Retry later; no tasks were published.'
    if isinstance(error, (httpx.TimeoutException, TimeoutError)):
        return 'provider_timeout', 'The AI request timed out. Retry the saved draft or reduce its scope; no tasks were published.'
    if isinstance(error, ValidationError):
        return 'output_validation', 'The AI response did not match the required planning format. Retry or reduce the brief; no tasks were published.'
    if isinstance(error, HTTPException):
        if error.status_code == 429:
            return 'application_quota', 'TaskIQ AI processing limits were reached. Wait for the quota window before retrying.'
        return 'context_or_access', 'Project context or access changed. Refresh the plan and review its context before retrying.'
    return 'validation_or_internal', 'Generation could not complete or failed validation. Check AI availability, access and project context, then retry.'


class CreatePlan(Strict):
    request_id: UUID
    title: str=Field(min_length=1,max_length=160,pattern=r'\S')
    brief: str=Field(default='',max_length=100000)
    meeting_id: UUID | None=None
    requirement_ids: list[UUID]=Field(default_factory=list,max_length=20)


class Version(Strict):
    version: int=Field(ge=1,le=2147483647)


class EditPlan(Version):
    data: PlanData


class Approve(Version):
    acknowledge_assumptions: bool=False


def snapshot(db,project_id,selected):
    profile=db.get(ProjectProfile,project_id)
    reqs=list(db.scalars(select(Requirement).where(Requirement.project_id==project_id,Requirement.id.in_(selected)))) if selected else []
    if len(reqs)!=len(selected):
        raise HTTPException(422,'Selected requirements must belong to this project')
    if any(r.data['status'] in ('Archived','Out of scope') for r in reqs):
        raise HTTPException(422,'Do not plan archived or out-of-scope requirements')
    tasks=db.execute(select(Task.id,Task.description,Task.status,Task.assignee_id,Task.due_date).where(Task.project_id==project_id).order_by(Task.id).limit(501)).all()
    if len(tasks)>500:
        raise HTTPException(422,'Planning supports up to 500 existing tasks per project')
    payload={'profile':profile.data if profile else {},'selected_requirement_ids':sorted(selected),
             'requirements':[{'id':r.id,'version':r.version,'data':r.data} for r in sorted(reqs,key=lambda r:r.id)],
             'existing_task_summaries':[{'id':t.id,'description':t.description[:200],'status':t.status} for t in tasks]}
    payload['fingerprint']=digest(json.dumps({'profile_version':profile.version if profile else 0,'requirements':payload['requirements'],
        'tasks':[(t.id,t.description,t.status,t.assignee_id,t.due_date) for t in tasks]},sort_keys=True))
    if len(json.dumps(payload).encode())>100000:
        raise HTTPException(422,'Project context is too large; select fewer requirements for this plan')
    return payload


def find_plan(db,project_id,plan_id):
    row=db.scalar(select(DeliveryPlan).where(DeliveryPlan.id==plan_id,DeliveryPlan.project_id==project_id).execution_options(populate_existing=True))
    if not row:
        raise HTTPException(404,'Plan not found')
    return row


def current_context(db,plan):
    if snapshot(db,plan.project_id,plan.context['selected_requirement_ids'])['fingerprint']!=plan.context['fingerprint']:
        raise HTTPException(409,'Project context changed. Create a new plan using the current context; this draft is retained for comparison.')


def audit(db,plan,actor):
    plan.updated_at=now()
    db.add(PlanRevision(plan_id=plan.id,version=plan.version,status=plan.status,data=plan.data,actor_id=actor,created_at=now()))


def plan_json(db,p,detail=True):
    result={k:getattr(p,k) for k in ('id','project_id','meeting_id','title','status','stage','version','attempt','created_at','updated_at','error')}
    if detail:
        data=PlanData.model_validate(p.data)
        result.update(data=p.data,source_text=p.source_text,context=p.context,missing_coverage=coverage(data),
            blocking_questions=[q.key for q in data.questions if q.blocking and not q.answer.strip()],
            published_tasks=[{'id':t.id,'key':t.plan_item_key} for t in db.execute(select(Task.id,Task.plan_item_key).where(Task.delivery_plan_id==p.id))])
    return result


@router.get('')
def list_plans(project_id:str,auth:Identity=Depends(identity),db:Session=Depends(get_db)):
    project_access(db,project_id,auth.user.id)
    fields=[getattr(DeliveryPlan,k) for k in ('id','project_id','meeting_id','title','status','stage','version','attempt','created_at','updated_at','error')]
    return [plan_json(db,p,False) for p in db.scalars(select(DeliveryPlan).options(load_only(*fields)).where(DeliveryPlan.project_id==project_id).order_by(DeliveryPlan.created_at.desc(),DeliveryPlan.id).limit(100))]


@router.post('',status_code=201)
def create_plan(project_id:str,body:CreatePlan,auth:Identity=Depends(identity),db:Session=Depends(get_db)):
    mutation_limit(db,auth.user.id)
    writable(db,project_id,auth.user.id)
    pid=str(body.request_id)
    source=body.brief.strip()
    if body.meeting_id:
        if source:
            raise HTTPException(422,'Choose a saved meeting or a brief, not both')
        meeting=db.scalar(select(Meeting).where(Meeting.id==str(body.meeting_id),Meeting.project_id==project_id))
        if not meeting:
            raise HTTPException(422,'Choose a saved meeting in this project')
        source=meeting.source_text
    if not 10<=len(source)<=100000:
        raise HTTPException(422,'Provide a brief or saved source of 10–100,000 characters, within the JSON request byte limit')
    existing=db.get(DeliveryPlan,pid)
    if existing:
        same=(existing.project_id==project_id and existing.title==body.title and existing.source_text==source and
              existing.meeting_id==(str(body.meeting_id) if body.meeting_id else None) and existing.context['selected_requirement_ids']==sorted(set(map(str,body.requirement_ids))))
        if not same:
            raise HTTPException(409,'Request ID already used for a different plan')
        return plan_json(db,existing)
    if db.scalar(select(func.count()).select_from(DeliveryPlan).where(DeliveryPlan.project_id==project_id))>=100:
        raise HTTPException(409,'Plan limit reached (100 per project)')
    row=DeliveryPlan(id=pid,project_id=project_id,meeting_id=str(body.meeting_id) if body.meeting_id else None,created_by=auth.user.id,
        title=body.title,source_text=source,context=snapshot(db,project_id,sorted(set(map(str,body.requirement_ids)))),data=PlanData().model_dump(),
        status='Draft',stage='requirements',version=1,attempt=0,lease_until=0,created_at=now(),updated_at=now(),error='')
    db.add(row); db.flush(); audit(db,row,auth.user.id); db.commit()
    return plan_json(db,row)


@router.get('/{plan_id}')
def get_plan(project_id:str,plan_id:str,auth:Identity=Depends(identity),db:Session=Depends(get_db)):
    project_access(db,project_id,auth.user.id)
    return plan_json(db,find_plan(db,project_id,plan_id))


@router.get('/{plan_id}/history')
def history(project_id:str,plan_id:str,auth:Identity=Depends(identity),db:Session=Depends(get_db)):
    project_access(db,project_id,auth.user.id); find_plan(db,project_id,plan_id)
    return [{'version':r.version,'status':r.status,'actor_id':r.actor_id,'created_at':r.created_at}
            for r in db.scalars(select(PlanRevision).options(load_only(PlanRevision.plan_id,PlanRevision.version,PlanRevision.status,PlanRevision.actor_id,PlanRevision.created_at)).where(PlanRevision.plan_id==plan_id).order_by(PlanRevision.version.desc()).limit(200))]


@router.get('/{plan_id}/history/{version}')
def history_version(project_id:str,plan_id:str,version:int=Path(ge=1,le=2147483647),auth:Identity=Depends(identity),db:Session=Depends(get_db)):
    project_access(db,project_id,auth.user.id); find_plan(db,project_id,plan_id)
    row=db.get(PlanRevision,(plan_id,version))
    if not row: raise HTTPException(404,'Revision not found')
    return {'version':row.version,'status':row.status,'data':row.data,'actor_id':row.actor_id,'created_at':row.created_at}


@router.post('/{plan_id}/generate')
def generate(project_id:str,plan_id:str,body:Version,auth:Identity=Depends(identity),db:Session=Depends(get_db)):
    mutation_limit(db,auth.user.id); project=writable(db,project_id,auth.user.id)
    p=find_plan(db,project_id,plan_id); version_check(p,body.version)
    if not config.AI_ENABLED:
        raise HTTPException(503,'AI is disabled; enable and verify the provider before generating a plan')
    if p.status not in ('Draft','Failed') or p.attempt>=6 or p.version>=180:
        raise HTTPException(409,'This plan cannot be queued; refresh its current state')
    if p.stage=='tasks': membership(db,project.workspace_id,auth.user.id,{'Admin'})
    current_context(db,p)
    p.status='Queued'; p.job_actor_id=auth.user.id; p.error=''; p.version+=1
    audit(db,p,auth.user.id); db.commit()
    return plan_json(db,p)


@router.post('/{plan_id}/cancel')
def cancel(project_id:str,plan_id:str,body:Version,auth:Identity=Depends(identity),db:Session=Depends(get_db)):
    mutation_limit(db,auth.user.id); writable(db,project_id,auth.user.id)
    p=find_plan(db,project_id,plan_id); version_check(p,body.version)
    if p.status not in ('Queued','Running'):
        raise HTTPException(409,'There is no pending generation to cancel')
    p.status='Failed'; p.error='Cancelled by a reviewer. No pending result will be saved; retry explicitly if needed.'
    p.version+=1; p.lease_until=0; audit(db,p,auth.user.id); db.commit()
    return plan_json(db,p)


@router.put('/{plan_id}')
def edit(project_id:str,plan_id:str,body:EditPlan,auth:Identity=Depends(identity),db:Session=Depends(get_db)):
    mutation_limit(db,auth.user.id); writable(db,project_id,auth.user.id)
    p=find_plan(db,project_id,plan_id); version_check(p,body.version)
    if p.status not in ('Requirements review','Plan review') or p.version>=180:
        raise HTTPException(409,'Only a reviewable draft can be edited')
    try:
        validate_plan(body.data,p.source_text)
    except ValueError as error:
        raise HTTPException(422,str(error))
    if p.status=='Requirements review' and body.data.tasks:
        raise HTTPException(422,'Approve requirements before adding engineering tasks')
    if p.status=='Plan review' and body.data.model_dump()['requirements']!=p.data['requirements']:
        raise HTTPException(409,'Requirements have already been approved; create a new plan to change scope')
    p.data=body.data.model_dump(mode='json'); p.version+=1
    audit(db,p,auth.user.id); db.commit()
    return plan_json(db,p)


def approval_checks(db,p,body):
    version_check(p,body.version); current_context(db,p)
    if p.version>=180:
        raise HTTPException(409,'Revision limit reached. Create a new plan to continue planning.')
    data=validate_plan(PlanData.model_validate(p.data),p.source_text)
    if not body.acknowledge_assumptions:
        raise HTTPException(422,'Explicitly acknowledge the assumptions and provisional estimates')
    if any(q.blocking and not q.answer.strip() for q in data.questions):
        raise HTTPException(422,'Answer blocking clarification questions before approval')
    if not any(r.included for r in data.requirements):
        raise HTTPException(422,'Include at least one requirement')
    if any(r.included and not r.acceptance.strip() for r in data.requirements):
        raise HTTPException(422,'Define acceptance conditions for every included requirement')
    return data


@router.post('/{plan_id}/approve-requirements')
def approve_requirements(project_id:str,plan_id:str,body:Approve,auth:Identity=Depends(identity),db:Session=Depends(get_db)):
    mutation_limit(db,auth.user.id); project=writable(db,project_id,auth.user.id)
    membership(db,project.workspace_id,auth.user.id,{'Admin'})
    p=find_plan(db,project_id,plan_id)
    if p.status!='Requirements review':
        raise HTTPException(409,'Requirements are not ready for approval')
    approval_checks(db,p,body)
    if not config.AI_ENABLED:
        raise HTTPException(503,'AI is disabled')
    p.status='Queued'; p.stage='tasks'; p.job_actor_id=auth.user.id; p.attempt=0; p.version+=1
    audit(db,p,auth.user.id); db.commit()
    return plan_json(db,p)


@router.post('/{plan_id}/publish')
def publish(project_id:str,plan_id:str,body:Approve,auth:Identity=Depends(identity),db:Session=Depends(get_db)):
    mutation_limit(db,auth.user.id); project=writable(db,project_id,auth.user.id)
    membership(db,project.workspace_id,auth.user.id,{'Admin'})
    p=find_plan(db,project_id,plan_id)
    if p.status=='Published':
        if body.version==p.published_version and body.acknowledge_assumptions and p.published_by==auth.user.id:
            return plan_json(db,p)
        raise HTTPException(409,'This plan was already published')
    if p.status!='Plan review':
        raise HTTPException(409,'The engineering plan is not ready for publication')
    data=approval_checks(db,p,body)
    if coverage(data) or not data.tasks:
        raise HTTPException(422,'Every included requirement must be covered by engineering tasks')
    if db.scalar(select(func.count()).select_from(Task).where(Task.project_id==project_id))+len(data.tasks)>500:
        raise HTTPException(422,'Publication would exceed the 500-task planning limit')
    rows={}
    for item in data.tasks:
        task=Task(project_id=project_id,description=f'{item.title}\n{item.description}\nAcceptance: {item.acceptance}',
                  delivery_plan_id=p.id,plan_item_key=item.key,priority='Medium',status='To Do',owner='',due_date='')
        db.add(task); rows[item.key]=task
    db.flush()
    for item in data.tasks:
        estimate={'remaining_min_minutes':item.remaining_min_minutes,'remaining_max_minutes':item.remaining_max_minutes,
                  'required_role':item.required_role,'required_skills':item.required_skills,'rationale':item.estimate_basis,
                  'depends_on':[rows[k].id for k in item.depends_on]}
        db.add(WorkEstimate(task_id=rows[item.key].id,data=estimate,version=1,updated_at=now(),updated_by=auth.user.id))
    p.published_version=p.version; p.published_by=auth.user.id; p.status='Published'; p.version+=1
    audit(db,p,auth.user.id); db.commit()
    return plan_json(db,p)


def process_one_plan():
    """Claim one persisted job; release DB before inference; reject stale completions."""
    with database.SessionLocal() as db:
        candidate=db.scalar(select(DeliveryPlan).options(load_only(DeliveryPlan.id,DeliveryPlan.project_id)).where((DeliveryPlan.status=='Queued')|((DeliveryPlan.status=='Running')&(DeliveryPlan.lease_until<now()))).order_by(DeliveryPlan.created_at).limit(1))
        if not candidate:
            return False
        project=db.get(Project,candidate.project_id)
        db.execute(select(Workspace).where(Workspace.id==project.workspace_id).with_for_update()).scalar_one()
        p=find_plan(db,candidate.project_id,candidate.id)
        if p.status!='Queued' and not (p.status=='Running' and p.lease_until<now()):
            return True
        pid,project_id,actor=p.id,p.project_id,p.job_actor_id
        starting_version=p.version
        try:
            if not actor or not db.get(Membership,(project.workspace_id,actor)):
                raise ValueError('Actor removed')
            membership(db,project.workspace_id,actor,{'Admin','Member'})
            if p.stage=='tasks': membership(db,project.workspace_id,actor,{'Admin'})
            current_context(db,p)
            if not config.AI_ENABLED or p.attempt>=6:
                raise ValueError('AI disabled or retry cap')
            # Charge actual attempts, including recovery after a crashed process.
            ai_budget(db,project_id,actor)
            writable(db,project_id,actor)
            p=find_plan(db,project_id,pid)
            if p.status!='Queued' and not (p.status=='Running' and p.lease_until<now()):
                return True
            p.status='Running'; p.attempt+=1; p.lease_until=now()+180; p.version+=1
            token=p.version; stage=p.stage; source=p.source_text; context=p.context; reviewed=p.data
            audit(db,p,actor); db.commit()
            with ai_slot():
                raw=llm.generate_delivery_stage(stage,source,context,reviewed)
            writable(db,project_id,actor)
            p=find_plan(db,project_id,pid)
            if p.version!=token or p.status!='Running':
                return True
            current_context(db,p)
            if stage=='requirements':
                output=RequirementsOutput.model_validate(raw)
                if any(q.answer for q in output.questions) or any(not r.included for r in output.requirements):
                    raise ValueError('Model answered reviewer questions or excluded scope')
                data=PlanData(**output.model_dump(),tasks=[])
                p.status='Requirements review'
            else:
                membership(db,project.workspace_id,actor,{'Admin'})
                output=TechnicalOutput.model_validate(raw)
                if any(q.answer for q in output.questions):
                    raise ValueError('Model answered reviewer questions')
                data=PlanData(requirements=reviewed['requirements'],tasks=output.tasks,
                    questions=[*reviewed['questions'],*output.model_dump()['questions']],assumptions=[*reviewed['assumptions'],*output.assumptions])
                p.status='Plan review'
            validate_plan(data,source)
            p.data=data.model_dump(mode='json'); p.error=''; p.version+=1; p.lease_until=0
            audit(db,p,actor); db.commit()
        except Exception as error:
            db.rollback()
            category, message = generation_failure(error)
            p=find_plan(db,project_id,pid)
            # Never let an old process overwrite a newer attempt or publication.
            if (p.status=='Queued' and p.version==starting_version) or (p.status=='Running' and p.version==locals().get('token',starting_version)):
                p.status='Failed'; p.error=message; p.version+=1; p.lease_until=0
                audit(db,p,None); db.commit()
            logger.warning('Delivery generation failed category=%s', category)
    return True
