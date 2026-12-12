"""Phase 3 context and capacity. No AI scheduling or inferred availability."""
from datetime import date, timedelta
from typing import Annotated, Literal
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import select, func, delete
from sqlalchemy.orm import Session
from database import (get_db, Project, Task, User, Membership, Meeting, ProjectProfile,
                      Requirement, TeamProfile, TimeOff, WorkEstimate, CapacityReservation)
from security import Identity, identity, membership, project_access, mutation_limit, now
from routers.tasks import writable, find_task

router = APIRouter(prefix="/api", tags=["planning"])
Text = Annotated[str, Field(max_length=4000)]
Label = Annotated[str, Field(min_length=1, max_length=120, pattern=r"\S")]
Tags = Annotated[list[Label], Field(max_length=30)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @field_validator("*", mode="after")
    @classmethod
    def no_nul(cls, value):
        if isinstance(value, str) and "\x00" in value:
            raise ValueError("Text must not contain NUL characters")
        return value


class Milestone(Strict):
    title: Label
    target_date: date


class ProjectContext(Strict):
    client: str = Field(default="", max_length=160)
    goals: Text = ""
    intended_users: Text = ""
    product_type: Literal["New", "Existing"] = "New"
    architecture: Text = ""
    stack: Tags = []
    constraints: Text = ""
    priority: Literal["High", "Medium", "Low"] = "Medium"
    milestones: list[Milestone] = Field(default_factory=list, max_length=30)


class ContextWrite(Strict):
    version: int = Field(ge=0)
    data: ProjectContext


class RequirementData(Strict):
    title: Label
    outcome: str = Field(min_length=1, max_length=4000, pattern=r"\S")
    acceptance: Text = ""
    assumptions: Text = ""
    questions: Text = ""
    source_note: Text = ""
    source_meeting_id: UUID | None = None
    status: Literal["Proposed", "Approved", "Out of scope", "Archived"] = "Proposed"
    requested_date: date | None = None
    depends_on: list[UUID] = Field(default_factory=list, max_length=50)


class RequirementWrite(Strict):
    version: int = Field(ge=0)
    data: RequirementData


class TeamData(Strict):
    delivery_role: str = Field(default="", max_length=120)
    skills: Tags = []
    experience: Text = ""
    timezone: str = Field(default="UTC", max_length=64)
    # Monday through Sunday; an explicit saved calendar is required for capacity.
    weekly_minutes: list[Annotated[int, Field(strict=True, ge=0, le=1440)]] = Field(min_length=7, max_length=7)
    time_off: list[date] = Field(default_factory=list, max_length=366)

    @field_validator("timezone")
    @classmethod
    def valid_timezone(cls, value):
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("Use an IANA timezone")
        return value

    @field_validator("time_off")
    @classmethod
    def unique_days(cls, value):
        return sorted(set(value))


class TeamWrite(Strict):
    version: int = Field(ge=0)
    data: TeamData


class EstimateData(Strict):
    remaining_min_minutes: int = Field(strict=True, ge=0, le=600000)
    remaining_max_minutes: int = Field(strict=True, ge=0, le=600000)
    required_role: str = Field(default="", max_length=120)
    required_skills: Tags = []
    rationale: Text = ""
    depends_on: list[Annotated[int, Field(strict=True, ge=1)]] = Field(default_factory=list, max_length=50)

    @model_validator(mode="after")
    def ordered(self):
        if self.remaining_max_minutes < self.remaining_min_minutes:
            raise ValueError("Maximum effort must be at least minimum effort")
        return self


class EstimateWrite(Strict):
    version: int = Field(ge=0)
    data: EstimateData


class ReservationWrite(Strict):
    version: int = Field(ge=0)
    minutes: int = Field(strict=True, ge=0, le=1440)


def record(row, default):
    return {"version": row.version if row else 0, "data": row.data if row else default,
            "updated_at": row.updated_at if row else None}


def version_check(row, version):
    if (row.version if row else 0) != version:
        raise HTTPException(409, "This record changed. Refresh before saving your edits.")


def save_record(db, cls, key, body, **extra):
    row = db.get(cls, key)
    version_check(row, body.version)
    if row is None:
        keys = list(cls.__table__.primary_key.columns.keys())
        values = key if isinstance(key, tuple) else (key,)
        row = cls(**dict(zip(keys, values)))
        db.add(row)
    row.data = body.data.model_dump(mode="json")
    row.version = body.version + 1
    row.updated_at = now()
    for k, v in extra.items():
        setattr(row, k, v)
    db.flush()
    return row


def check_graph(edges):
    # Iterative DFS avoids recursion depth failures on bounded but long chains.
    complete = set()
    for root in edges:
        active, stack = set(), [(root, False)]
        while stack:
            node, leaving = stack.pop()
            if leaving:
                active.discard(node)
                complete.add(node)
            elif node in active:
                raise HTTPException(422, "Dependencies must not contain a cycle")
            elif node not in complete:
                active.add(node)
                stack.append((node, True))
                stack.extend((child, False) for child in edges.get(node, []))


@router.get("/projects/{project_id}/context")
def get_context(project_id: str, auth: Identity = Depends(identity), db: Session = Depends(get_db)):
    project_access(db, project_id, auth.user.id)
    return record(db.get(ProjectProfile, project_id), ProjectContext().model_dump(mode="json"))


@router.put("/projects/{project_id}/context")
def put_context(project_id: str, body: ContextWrite, auth: Identity = Depends(identity), db: Session = Depends(get_db)):
    mutation_limit(db, auth.user.id)
    writable(db, project_id, auth.user.id)
    row = save_record(db, ProjectProfile, project_id, body)
    db.commit()
    return record(row, {})


@router.get("/projects/{project_id}/requirements")
def requirements(project_id: str, auth: Identity = Depends(identity), db: Session = Depends(get_db)):
    project_access(db, project_id, auth.user.id)
    rows = db.scalars(select(Requirement).where(Requirement.project_id == project_id).order_by(Requirement.id))
    return [{"id": r.id, **record(r, {})} for r in rows]


@router.put("/projects/{project_id}/requirements/{requirement_id}")
def put_requirement(project_id: str, requirement_id: UUID, body: RequirementWrite, auth: Identity = Depends(identity), db: Session = Depends(get_db)):
    mutation_limit(db, auth.user.id)
    writable(db, project_id, auth.user.id)
    rid = str(requirement_id)
    existing = db.get(Requirement, rid)
    if existing and existing.project_id != project_id:
        raise HTTPException(404, "Requirement not found")
    rows = list(db.scalars(select(Requirement).where(Requirement.project_id == project_id)))
    if not existing and len(rows) >= 200:
        raise HTTPException(409, "Requirement limit reached (200 per project)")
    targets = set(map(str, body.data.depends_on))
    if not targets.issubset({r.id for r in rows} - {rid}):
        raise HTTPException(422, "Dependencies must refer to other requirements in this project")
    source = body.data.source_meeting_id
    if source and not db.scalar(select(Meeting.id).where(Meeting.id == str(source), Meeting.project_id == project_id)):
        raise HTTPException(422, "Source meeting must belong to this project")
    edges = {r.id: r.data.get("depends_on", []) for r in rows}
    edges[rid] = list(targets)
    check_graph(edges)
    row = save_record(db, Requirement, rid, body, project_id=project_id)
    db.commit()
    return {"id": row.id, **record(row, {})}


def team_record(db, workspace_id, user_id):
    row = db.get(TeamProfile, (workspace_id, user_id))
    result = record(row, {"delivery_role": "", "skills": [], "experience": "", "timezone": "UTC", "weekly_minutes": [0]*7})
    result["data"] = dict(result["data"], time_off=[d.isoformat() for d in db.scalars(select(TimeOff.day).where(TimeOff.workspace_id == workspace_id, TimeOff.user_id == user_id).order_by(TimeOff.day))])
    return result


@router.get("/workspaces/{workspace_id}/planning-team")
def team(workspace_id: str, auth: Identity = Depends(identity), db: Session = Depends(get_db)):
    membership(db, workspace_id, auth.user.id)
    profiles = {p.user_id: p for p in db.scalars(select(TeamProfile).where(TeamProfile.workspace_id == workspace_id))}
    days = {}
    for off in db.scalars(select(TimeOff).where(TimeOff.workspace_id == workspace_id).order_by(TimeOff.day)):
        days.setdefault(off.user_id, []).append(off.day.isoformat())
    people = db.execute(select(User, Membership.role).join(Membership).where(Membership.workspace_id == workspace_id).order_by(User.name, User.id))
    result = []
    for u, role in people:
        info = record(profiles.get(u.id), {"delivery_role": "", "skills": [], "experience": "", "timezone": "UTC", "weekly_minutes": [0]*7})
        info["data"] = dict(info["data"], time_off=days.get(u.id, []))
        result.append({"id": u.id, "name": u.name, "workspace_role": role, **info})
    return result


@router.put("/workspaces/{workspace_id}/planning-team/{user_id}")
def put_team(workspace_id: str, user_id: str, body: TeamWrite, auth: Identity = Depends(identity), db: Session = Depends(get_db)):
    mutation_limit(db, auth.user.id)
    actor = membership(db, workspace_id, auth.user.id, {"Admin", "Member"}, lock=True)
    membership(db, workspace_id, user_id)
    if actor.role != "Admin" and user_id != auth.user.id:
        raise HTTPException(403, "Only Admins can edit another member's planning profile")
    row = save_record(db, TeamProfile, (workspace_id, user_id), body)
    row.data = {k: v for k, v in row.data.items() if k != "time_off"}
    db.execute(delete(TimeOff).where(TimeOff.workspace_id == workspace_id, TimeOff.user_id == user_id))
    db.add_all([TimeOff(workspace_id=workspace_id, user_id=user_id, day=d) for d in body.data.time_off])
    db.commit()
    return team_record(db, workspace_id, user_id)


@router.get("/projects/{project_id}/estimates")
def estimates(project_id: str, auth: Identity = Depends(identity), db: Session = Depends(get_db)):
    project_access(db, project_id, auth.user.id)
    rows = db.execute(select(Task, WorkEstimate).outerjoin(WorkEstimate, WorkEstimate.task_id == Task.id).where(Task.project_id == project_id).order_by(Task.id).limit(501)).unique().all()
    if len(rows) > 500:
        raise HTTPException(422, "Planning currently supports up to 500 tasks per project")
    return [{"task_id": t.id, "description": t.description, "status": t.status, "assignee_id": t.assignee_id,
             "updated_by": e.updated_by if e else None, **record(e, None)} for t, e in rows]


@router.put("/projects/{project_id}/estimates/{task_id}")
def put_estimate(project_id: str, task_id: int, body: EstimateWrite, auth: Identity = Depends(identity), db: Session = Depends(get_db)):
    mutation_limit(db, auth.user.id)
    writable(db, project_id, auth.user.id)
    find_task(db, project_id, task_id)
    rows = list(db.scalars(select(Task.id).where(Task.project_id == project_id).limit(501)))
    if len(rows) > 500:
        raise HTTPException(422, "Planning currently supports up to 500 tasks per project")
    targets = set(body.data.depends_on)
    if not targets.issubset(set(rows) - {task_id}):
        raise HTTPException(422, "Dependencies must refer to other tasks in this project")
    edges = {e.task_id: e.data.get("depends_on", []) for e in db.scalars(select(WorkEstimate).where(WorkEstimate.task_id.in_(rows)))}
    edges[task_id] = list(targets)
    check_graph(edges)
    row = save_record(db, WorkEstimate, task_id, body, updated_by=auth.user.id)
    db.commit()
    return record(row, {})


@router.put("/workspaces/{workspace_id}/reservations/{user_id}/{project_id}/{day}")
def reserve(workspace_id: str, user_id: str, project_id: str, day: date, body: ReservationWrite, auth: Identity = Depends(identity), db: Session = Depends(get_db)):
    mutation_limit(db, auth.user.id)
    membership(db, workspace_id, auth.user.id, {"Admin"}, lock=True)
    membership(db, workspace_id, user_id)
    project = db.get(Project, project_id)
    if not project or project.workspace_id != workspace_id:
        raise HTTPException(404, "Project not found")
    if not db.get(TeamProfile, (workspace_id, user_id)):
        raise HTTPException(422, "Save a working calendar before reserving capacity")
    key = (workspace_id, user_id, project_id, day)
    row = db.get(CapacityReservation, key)
    version_check(row, body.version)
    if row is None:
        row = CapacityReservation(workspace_id=workspace_id, user_id=user_id, project_id=project_id, day=day)
        db.add(row)
    row.minutes, row.version = body.minutes, body.version + 1
    # Zero-minute tombstones preserve versions against stale re-creation.
    db.commit()
    return {"version": row.version, "minutes": row.minutes}


@router.get("/workspaces/{workspace_id}/capacity")
def capacity(workspace_id: str, start: date, end: date, auth: Identity = Depends(identity), db: Session = Depends(get_db)):
    membership(db, workspace_id, auth.user.id)
    if not 0 <= (end - start).days <= 61:
        raise HTTPException(422, "Choose an inclusive range of 1–62 days")
    dates = [start + timedelta(days=i) for i in range((end-start).days+1)]
    profiles = {p.user_id: p for p in db.scalars(select(TeamProfile).where(TeamProfile.workspace_id == workspace_id))}
    leave = {(t.user_id, t.day) for t in db.scalars(select(TimeOff).where(TimeOff.workspace_id == workspace_id, TimeOff.day >= start, TimeOff.day <= end))}
    reservations = list(db.scalars(select(CapacityReservation).where(CapacityReservation.workspace_id == workspace_id, CapacityReservation.day >= start, CapacityReservation.day <= end)))
    projects = {p.id: p.name for p in db.scalars(select(Project).where(Project.workspace_id == workspace_id))}
    # Aggregate in SQL: task volume does not create an unbounded Python result.
    workload = db.execute(select(Task.assignee_id, Task.project_id, func.count(Task.id), func.count(WorkEstimate.task_id), func.min(WorkEstimate.updated_at),
                                func.sum(WorkEstimate.data["remaining_min_minutes"].as_integer()), func.sum(WorkEstimate.data["remaining_max_minutes"].as_integer()))
        .outerjoin(WorkEstimate, WorkEstimate.task_id == Task.id).where(Task.project_id.in_(projects), Task.status != "Done")
        .group_by(Task.assignee_id, Task.project_id)).all()
    rows = []
    for u in db.scalars(select(User).join(Membership).where(Membership.workspace_id == workspace_id).order_by(User.name, User.id)):
        profile = profiles.get(u.id)
        data = profile.data if profile else {}
        own = [r for r in reservations if r.user_id == u.id]
        daily = []
        for d in dates:
            available = (0 if (u.id, d) in leave else data.get("weekly_minutes", [0]*7)[d.weekday()]) if profile else None
            reserved = sum(r.minutes for r in own if r.day == d)
            daily.append({"day": d.isoformat(), "calendar_minutes": available, "reserved_minutes": reserved,
                          "unreserved_minutes": None if available is None else available-reserved, "time_off": (u.id, d) in leave})
        unknown = sum(total-estimated for uid, _, total, estimated, _, _, _ in workload if uid == u.id)
        stale = any(updated is not None and updated < now()-7*86400 for uid, _, _, _, updated, _, _ in workload if uid == u.id)
        rows.append({"id": u.id, "name": u.name, "calendar_configured": bool(profile), "timezone": data.get("timezone"),
                     "skills": data.get("skills", []), "delivery_role": data.get("delivery_role", ""),
                     "daily": daily, "calendar_minutes": sum(d["calendar_minutes"] or 0 for d in daily) if profile else None,
                     "reserved_minutes": sum(r.minutes for r in own), "unknown_estimate_tasks": unknown, "stale_estimates": stale,
                     "unfinished_tasks": sum(total for uid, _, total, _, _, _, _ in workload if uid == u.id),
                     "project_workload": [{"project_id": pid, "project_name": projects[pid], "unfinished_tasks": total,
                                           "unknown_estimate_tasks": total-estimated, "remaining_min_minutes": low or 0, "remaining_max_minutes": high or 0}
                                          for uid, pid, total, estimated, _, low, high in workload if uid == u.id],
                     "reservations": [{"project_id": r.project_id, "project_name": projects[r.project_id], "day": r.day.isoformat(), "minutes": r.minutes, "version": r.version} for r in own]})
    return {"start": start.isoformat(), "end": end.isoformat(), "members": rows,
            "unassigned_tasks": sum(total for uid, _, total, _, _, _, _ in workload if uid is None),
            "note": "Dates use each member's local calendar. Unreserved time is not a delivery promise: estimates are not scheduled reservations. All unfinished tasks across the workspace are counted regardless of deadline."}
