"""Typed planning contracts. Derived engineering work is not a verbatim commitment."""
from typing import Annotated, Literal
from pydantic import Field, model_validator
from routers.planning import Strict, check_graph

Label = Annotated[str, Field(min_length=1,max_length=160,pattern=r'\S')]
Text = Annotated[str, Field(max_length=2000)]
SkillLabel = Annotated[str, Field(min_length=1,max_length=120,pattern=r'\S')]
RKey = Annotated[str, Field(pattern=r'^R[1-9][0-9]{0,2}$')]
TKey = Annotated[str, Field(pattern=r'^T[1-9][0-9]{0,2}$')]


class Question(Strict):
    key: Annotated[str, Field(pattern=r'^[A-Z][A-Z0-9]{0,19}$')]
    text: Label
    blocking: bool = True
    answer: Text = ''


class PlanRequirement(Strict):
    key: RKey
    title: Label
    outcome: Annotated[str,Field(min_length=1,max_length=2000,pattern=r'\S')]
    acceptance: Text = ''
    basis: Literal['Explicit','Derived']
    source_quote: Text = ''
    rationale: Text = ''
    included: bool = True
    exclusion_reason: Text = ''


class PlanTask(Strict):
    key: TKey
    title: Label
    description: Annotated[str,Field(min_length=1,max_length=1800,pattern=r'\S')]
    acceptance: Annotated[str,Field(min_length=1,max_length=1800,pattern=r'\S')]
    requirement_keys: list[RKey] = Field(min_length=1,max_length=20)
    required_role: SkillLabel
    required_skills: list[SkillLabel] = Field(default_factory=list,max_length=20)
    remaining_min_minutes: int = Field(strict=True,ge=1,le=600000)
    remaining_max_minutes: int = Field(strict=True,ge=1,le=600000)
    estimate_basis: Annotated[str,Field(min_length=1,max_length=2000,pattern=r'\S')]
    depends_on: list[TKey] = Field(default_factory=list,max_length=40)

    @model_validator(mode='after')
    def bounds(self):
        if self.remaining_min_minutes>self.remaining_max_minutes:
            raise ValueError('Effort range is reversed')
        return self


class RequirementsOutput(Strict):
    requirements: list[PlanRequirement] = Field(min_length=1,max_length=20)
    questions: list[Question] = Field(default_factory=list,max_length=20)
    assumptions: list[Label] = Field(default_factory=list,max_length=20)


class TechnicalOutput(Strict):
    tasks: list[PlanTask] = Field(min_length=1,max_length=40)
    questions: list[Question] = Field(default_factory=list,max_length=20)
    assumptions: list[Label] = Field(default_factory=list,max_length=20)


class PlanData(Strict):
    requirements: list[PlanRequirement] = Field(default_factory=list,max_length=20)
    tasks: list[PlanTask] = Field(default_factory=list,max_length=40)
    questions: list[Question] = Field(default_factory=list,max_length=40)
    assumptions: list[Label] = Field(default_factory=list,max_length=40)


def validate_plan(data, source):
    if len(data.model_dump_json().encode())>100000:
        raise ValueError('Plan is too large for a review document; reduce the scope')
    rkeys=[r.key for r in data.requirements]
    tkeys=[t.key for t in data.tasks]
    qkeys=[q.key for q in data.questions]
    if any(len(keys)!=len(set(keys)) for keys in (rkeys,tkeys,qkeys)):
        raise ValueError('Duplicate requirement, task or question keys')
    for r in data.requirements:
        if (r.source_quote and r.source_quote not in source) or (r.basis=='Explicit' and not r.source_quote):
            raise ValueError('Explicit requirements need an exact passage from the saved source')
        if not r.included and not r.exclusion_reason.strip():
            raise ValueError('Explain why a requirement is excluded')
        if r.basis=='Derived' and not r.rationale.strip():
            raise ValueError('Derived requirements need a technical rationale')
    included={r.key for r in data.requirements if r.included}
    for t in data.tasks:
        if not set(t.requirement_keys).issubset(included):
            raise ValueError('Every task must link to included requirements')
        if t.key in t.depends_on or not set(t.depends_on).issubset(set(tkeys)):
            raise ValueError('Invalid task dependency')
    check_graph({t.key:t.depends_on for t in data.tasks})
    return data


def coverage(data):
    linked={key for t in data.tasks for key in t.requirement_keys}
    return [r.key for r in data.requirements if r.included and r.key not in linked]
