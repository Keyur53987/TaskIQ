"""Phase 5A: bounded, authorized allocation previews with no external calls."""
from datetime import date
from typing import Annotated
from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session, lazyload
from database import get_db, Project, Task, User, Membership, TeamProfile, TimeOff, WorkEstimate, CapacityReservation
from security import Identity, identity, project_access, mutation_limit, now
from routers.planning import Strict
from allocation import scenarios

router = APIRouter(prefix='/api/projects/{project_id}/allocation', tags=['allocation'])


class Preview(Strict):
    start: date
    end: date
    task_ids: list[Annotated[int, Field(strict=True, ge=1)]] = Field(min_length=1, max_length=40)

    @model_validator(mode='after')
    def valid_range(self):
        if not 0 <= (self.end-self.start).days <= 61:
            raise ValueError('Choose an inclusive window of 1–62 days')
        if len(set(self.task_ids)) != len(self.task_ids) or any(i <= 0 for i in self.task_ids):
            raise ValueError('Select distinct positive task IDs')
        return self


@router.post('/preview')
def preview(project_id: str, body: Preview, auth: Identity = Depends(identity), db: Session = Depends(get_db)):
    mutation_limit(db, auth.user.id)
    project, _ = project_access(db, project_id, auth.user.id)
    # One query loads a bounded cross-project workload; do not fetch meeting text.
    project_ids = select(Project.id).where(Project.workspace_id == project.workspace_id)
    tasks = list(db.scalars(select(Task).options(lazyload(Task.source_proposal)).where(Task.project_id.in_(project_ids)).order_by(Task.id).limit(2001)))
    if len(tasks) > 2000:
        raise HTTPException(422, 'Allocation previews currently support up to 2,000 tasks per workspace')
    available = {t.id for t in tasks if t.project_id == project_id}
    if not set(body.task_ids).issubset(available):
        raise HTTPException(422, 'Selected tasks must belong to this project')
    estimates = {e.task_id: {'data': e.data, 'updated_at': e.updated_at} for e in db.scalars(select(WorkEstimate).where(WorkEstimate.task_id.in_([t.id for t in tasks])))}
    profiles = {p.user_id: p.data for p in db.scalars(select(TeamProfile).where(TeamProfile.workspace_id == project.workspace_id))}
    leave = {}
    for off in db.scalars(select(TimeOff).where(TimeOff.workspace_id == project.workspace_id, TimeOff.day >= body.start, TimeOff.day <= body.end)):
        leave.setdefault(off.user_id, []).append(off.day.isoformat())
    people = [{'id': u.id, 'name': u.name, 'workspace_role': role, 'profile': profiles.get(u.id), 'leave': leave.get(u.id, [])}
              for u, role in db.execute(select(User, Membership.role).join(Membership).where(Membership.workspace_id == project.workspace_id).order_by(User.id))]
    reservations = list(db.scalars(select(CapacityReservation).where(CapacityReservation.workspace_id == project.workspace_id,
                        CapacityReservation.day >= body.start, CapacityReservation.day <= body.end).limit(20001)))
    if len(reservations) > 20000:
        raise HTTPException(422, 'Too many reservations for one preview; choose a shorter window')
    payload = {'people': people, 'estimates': estimates,
               'tasks': [{k: getattr(t, k) for k in ('id', 'project_id', 'assignee_id', 'owner', 'status', 'priority', 'due_date')} for t in tasks],
               'reservations': [{'user_id': r.user_id, 'project_id': r.project_id, 'day': r.day.isoformat(), 'minutes': r.minutes} for r in reservations]}
    timestamp = now()
    # Finish the read transaction before CPU scheduling; previews do not reserve.
    db.rollback()
    return scenarios(payload, body.task_ids, body.start, body.end, timestamp)
