"""Scheduling constraints and real authenticated cross-project preview behavior."""
from copy import deepcopy
from datetime import date, datetime, timezone
import pytest
from sqlalchemy import select
from allocation import scenarios, boundary
from database import Membership, TeamProfile, Task, WorkEstimate, CapacityReservation
from security import now

STAMP = int(datetime(2027, 1, 4, tzinfo=timezone.utc).timestamp())
START, END = date(2027, 1, 4), date(2027, 1, 8)


def person(uid, **changes):
    p = {'id': uid, 'name': uid, 'workspace_role': 'Member', 'leave': [],
         'profile': {'delivery_role': 'Frontend SDE', 'skills': ['React'], 'timezone': 'UTC', 'weekly_minutes': [480]*5+[0, 0]}}
    p.update(changes)
    return p


def task(tid, **changes):
    return dict({'id': tid, 'project_id': 'p', 'assignee_id': None, 'owner': '', 'status': 'To Do', 'priority': 'Medium', 'due_date': ''}, **changes)


def estimate(low=120, high=240, **changes):
    return {'updated_at': STAMP, 'data': dict({'remaining_min_minutes': low, 'remaining_max_minutes': high,
              'required_role': 'Frontend SDE', 'required_skills': ['React'], 'depends_on': []}, **changes)}


def sample():
    return {'people': [person('X'), person('Y')], 'tasks': [task(1)], 'estimates': {1: estimate()}, 'reservations': []}


def preview(s, selected=None, start=START, end=END):
    return scenarios(s, selected or [1], start, end, STAMP)


def test_recommends_y_when_x_is_busy_on_another_project_without_mutation():
    s = sample()
    s['tasks'].append(task(2, project_id='other', assignee_id='X'))
    s['estimates'][2] = estimate(2160, 2160)
    s['estimates'][1] = estimate(720, 960)
    original = deepcopy(s)
    upper = preview(s)['upper_estimate'][0]
    assert upper['user_id'] == 'Y'
    x = next(c for c in upper['candidates'] if c['user_id'] == 'X')
    assert x['available_minutes'] == 240 and x['shortfall_minutes'] == 720
    assert s == original


def test_same_project_reservation_covers_work_once_and_excess_stays_busy():
    s = sample(); s['people'] = [person('X')]
    s['tasks'].append(task(2, assignee_id='X'))
    s['estimates'][2] = estimate(480, 480)
    s['reservations'] = [{'user_id': 'X', 'project_id': 'p', 'day': START.isoformat(), 'minutes': 480}]
    row = preview(s, end=date(2027, 1, 5))['upper_estimate'][0]
    assert row['start'] == '2027-01-05'
    assert row['candidates'][0]['available_minutes'] == 480
    # Reserving time for another project cannot cover this project's work.
    s['reservations'][0]['project_id'] = 'other'
    assert preview(s, end=date(2027, 1, 5))['upper_estimate'][0]['status'] == 'Blocked'


@pytest.mark.parametrize('kind', ['missing', 'stale', 'role', 'skill', 'calendar', 'viewer', 'leave'])
def test_unknown_or_ineligible_people_are_not_recommended(kind):
    s = sample(); s['people'] = [person('X')]
    p = s['people'][0]
    if kind in ('missing', 'stale'):
        s['tasks'].append(task(2, assignee_id='X'))
        if kind == 'stale': s['estimates'][2] = dict(estimate(), updated_at=1)
    if kind == 'role': p['profile']['delivery_role'] = 'Backend SDE'
    if kind == 'skill': p['profile']['skills'] = ['Python']
    if kind == 'calendar': p['profile'] = None
    if kind == 'viewer': p['workspace_role'] = 'Viewer'
    if kind == 'leave': p['leave'] = ['2027-01-04']
    row = preview(s, end=START)['upper_estimate'][0]
    assert row['status'] == 'Blocked' and not row['candidates'][0]['fits']


def test_dependency_schedules_wait_for_prior_local_day_in_utc():
    s = sample()
    s['people'][0]['profile']['timezone'] = 'Etc/GMT+12'
    s['people'][1]['profile']['timezone'] = 'Pacific/Kiritimati'
    s['people'][1]['profile']['delivery_role'] = 'QA'
    s['tasks'].append(task(2)); s['estimates'][2] = estimate(depends_on=[1], required_role='QA')
    rows = preview(s, [2, 1])['upper_estimate']
    a, b = next(r for r in rows if r['task_id'] == 1), next(r for r in rows if r['task_id'] == 2)
    assert a['end'] == '2027-01-04' and b['start'] == '2027-01-07'
    assert boundary(date.fromisoformat(b['start']), b['timezone']) >= boundary(date(2027, 1, 5), a['timezone'])


def test_incomplete_unselected_prerequisite_blocks_and_done_unblocks():
    s = sample(); s['tasks'].append(task(2)); s['estimates'][1]['data']['depends_on'] = [2]
    assert preview(s)['upper_estimate'][0]['status'] == 'Blocked'
    s['tasks'][1]['status'] = 'Done'
    assert preview(s)['upper_estimate'][0]['status'] == 'Proposed'


def test_shared_capacity_cannot_be_reused_by_two_preview_tasks():
    s = sample(); s['people'] = [person('X')]
    s['tasks'].append(task(2)); s['estimates'][2] = estimate(300, 300)
    row = preview(s, [1, 2], end=START)['upper_estimate']
    assert row[0]['status'] == 'Proposed' and row[1]['status'] == 'Blocked'


def test_deadlines_and_lower_upper_effort_are_distinct_constraints():
    s = sample(); s['people'] = [person('X')]
    s['estimates'][1] = estimate(120, 600)
    s['tasks'][0]['due_date'] = START.isoformat()
    result = preview(s)
    assert result['lower_estimate'][0]['status'] == 'Proposed'
    assert result['upper_estimate'][0]['status'] == 'Blocked'
    s['tasks'][0]['due_date'] = 'Friday'
    assert 'Clarify' in preview(s)['lower_estimate'][0]['reason']


def test_assigned_or_named_owner_work_is_never_automatically_moved():
    for changes in ({'assignee_id': 'X'}, {'owner': 'A client-named developer'}, {'status': 'In Progress'}):
        s = sample(); s['tasks'][0].update(changes)
        assert preview(s)['upper_estimate'][0]['status'] == 'Blocked'


def test_cycle_missing_role_and_stale_selected_estimate_have_explicit_blockers():
    s = sample(); s['tasks'].append(task(2)); s['estimates'][1]['data']['depends_on'] = [2]
    s['estimates'][2] = estimate(depends_on=[1])
    assert all(r['status'] == 'Blocked' for r in preview(s, [1, 2])['upper_estimate'])
    s = sample(); s['estimates'][1] = estimate(required_role='', required_skills=[])
    assert 'Specify' in preview(s)['upper_estimate'][0]['reason']
    s['estimates'][1]['updated_at'] = 1
    assert 'current' in preview(s)['upper_estimate'][0]['reason']


def test_api_uses_workspace_load_and_does_not_write_assignments(client, project, account, store):
    user, w, p = project
    y = account('y@example.com', login=False)
    with store.begin() as db:
        db.add(Membership(workspace_id=w['id'], user_id=y['id'], role='Member'))
        for uid in (user['id'], y['id']):
            db.add(TeamProfile(workspace_id=w['id'], user_id=uid, data=person(uid)['profile'], version=1, updated_at=now()))
    other = client.post(f"/api/workspaces/{w['id']}/projects", json={'name': 'Another client'}).json()
    with store.begin() as db:
        a = Task(project_id=p['id'], description='Frontend feature')
        b = Task(project_id=other['id'], description='Confidential other project work', assignee_id=user['id'])
        db.add_all([a, b]); db.flush(); tid = a.id
        db.add_all([WorkEstimate(task_id=a.id, data=estimate(720, 960)['data'], version=1, updated_at=now()),
                    WorkEstimate(task_id=b.id, data=estimate(2160, 2160)['data'], version=1, updated_at=now())])
    response = client.post(f"/api/projects/{p['id']}/allocation/preview", json={'start': '2027-01-04', 'end': '2027-01-08', 'task_ids': [tid]})
    assert response.status_code == 200, response.text
    assert response.json()['upper_estimate'][0]['user_id'] == y['id']
    assert 'Confidential' not in response.text
    with store() as db:
        assert db.get(Task, tid).assignee_id is None
        assert list(db.scalars(select(CapacityReservation))) == []


def test_api_enforces_tenant_scope_csrf_and_bounded_input(client, project, account):
    _, _, p = project
    path = f"/api/projects/{p['id']}/allocation/preview"
    body = {'start': '2027-01-04', 'end': '2027-01-08', 'task_ids': [1]}
    assert client.post(path, json=body).status_code == 422  # not in project
    for change in ({'task_ids': [True]}, {'task_ids': [1, 1]}, {'task_ids': list(range(1, 42))}, {'end': '2028-01-01'}, {'end': '2027-01-01'}):
        assert client.post(path, json=dict(body, **change)).status_code == 422
    client.headers.pop('X-CSRF-Token')
    assert client.post(path, json=body).status_code == 403
    account('outsider@example.com')
    assert client.post(path, json=body).status_code == 404
