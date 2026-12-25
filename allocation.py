"""Deterministic, read-only allocation scenarios on member-local calendar days.

No model calls, employee rankings or inferred working hours. A bounded greedy
schedule is an explanation of recorded inputs, not an optimal delivery promise.
"""
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo


def boundary(day, zone):
    return datetime.combine(day, time.min, ZoneInfo(zone)).astimezone(timezone.utc)


def norm(value):
    return value.strip().casefold()


def scenarios(snapshot, selected, start, end, timestamp):
    days = [start + timedelta(days=i) for i in range((end-start).days+1)]
    tasks = {t['id']: t for t in snapshot['tasks']}
    people = {p['id']: p for p in snapshot['people']}
    estimates = snapshot['estimates']
    chosen = set(selected)
    # All unfinished assigned work is counted, even if its due date is later.
    # Project reservations cover that project's workload once, not twice.
    background, unknown, stale = {}, set(), set()
    for t in tasks.values():
        uid = t['assignee_id']
        if not uid or t['status'] == 'Done':
            continue
        estimate = estimates.get(t['id'])
        if not estimate:
            unknown.add(uid)
            continue
        if estimate['updated_at'] < timestamp - 7*86400:
            stale.add(uid)
        key = (uid, t['project_id'])
        background[key] = background.get(key, 0) + estimate['data']['remaining_max_minutes']
    base = {uid: {} for uid in people}
    reserved, by_day = {}, {}
    for r in snapshot['reservations']:
        key = (r['user_id'], r['project_id'])
        reserved[key] = reserved.get(key, 0) + r['minutes']
        day_key = (r['user_id'], r['day'])
        by_day[day_key] = by_day.get(day_key, 0) + r['minutes']
    for uid, p in people.items():
        profile = p['profile']
        if not profile:
            continue
        for d in days:
            planned = by_day.get((uid, d.isoformat()), 0)
            minutes = 0 if d.isoformat() in p['leave'] else profile['weekly_minutes'][d.weekday()]
            base[uid][d] = max(0, minutes-planned)
        backlog = sum(max(0, effort-reserved.get(key, 0))
                      for key, effort in background.items() if key[0] == uid)
        for d in days:
            used = min(backlog, base[uid][d])
            base[uid][d] -= used
            backlog -= used

    def run(effort_field):
        free = {uid: dict(values) for uid, values in base.items()}
        pending, result, finishes = set(selected), {}, {}
        while pending:
            ready = [tid for tid in pending if not (set(estimates.get(tid, {}).get('data', {}).get('depends_on', [])) & pending)]
            if not ready:
                for tid in sorted(pending):
                    result[tid] = {'task_id': tid, 'status': 'Blocked', 'reason': 'Dependency cycle; review task estimates.', 'candidates': []}
                break
            for tid in sorted(ready, key=lambda x: ({'High': 0, 'Medium': 1, 'Low': 2}[tasks[x]['priority']], x)):
                pending.remove(tid)
                t, e = tasks[tid], estimates.get(tid)
                row = {'task_id': tid, 'status': 'Blocked', 'candidates': []}
                result[tid] = row
                if t['status'] != 'To Do' or t['assignee_id'] or t['owner'].strip():
                    row['reason'] = 'Existing owner or started/completed work is kept unchanged.'
                    continue
                if not e or e['updated_at'] < timestamp-7*86400:
                    row['reason'] = 'A current remaining-effort estimate is required (within seven days).'
                    continue
                data = e['data']
                if not data['required_role'].strip() and not data['required_skills']:
                    row['reason'] = 'Specify a required delivery role or skills before matching people.'
                    continue
                if data['remaining_max_minutes'] <= 0:
                    row['reason'] = 'No remaining effort; clarify whether the task is complete.'
                    continue
                deadline = end
                if t.get('due_date'):
                    try:
                        task_date = date.fromisoformat(t['due_date'])
                        if task_date.isoformat() != t['due_date']:
                            raise ValueError('Non-canonical date')
                        deadline = min(deadline, task_date)
                    except ValueError:
                        row['reason'] = 'Clarify the existing task deadline as YYYY-MM-DD before scheduling.'
                        continue
                deps = data['depends_on']
                unresolved = [dep for dep in deps if dep not in tasks or
                              (tasks[dep]['status'] != 'Done' and dep not in finishes)]
                if unresolved:
                    row['reason'] = 'An unfinished prerequisite has no feasible schedule in this preview.'
                    continue
                after = max((finishes[d] for d in deps if d in finishes), default=None)
                eligible = []
                for uid, person in people.items():
                    p = person['profile']
                    c = {'user_id': uid, 'name': person['name'], 'fits': False, 'available_minutes': None, 'shortfall_minutes': None}
                    row['candidates'].append(c)
                    if person['workspace_role'] == 'Viewer':
                        c['reason'] = 'Viewer access; delivery assignment is excluded.'
                    elif not p:
                        c['reason'] = 'Working calendar and skills are not configured.'
                    elif norm(data['required_role']) and norm(data['required_role']) != norm(p['delivery_role']):
                        c['reason'] = 'Required delivery role does not match.'
                    elif not {norm(s) for s in data['required_skills']}.issubset({norm(s) for s in p['skills']}):
                        c['reason'] = 'Missing declared required skills.'
                    elif uid in unknown or uid in stale:
                        c['reason'] = 'Existing assigned work has missing or stale estimates; availability is uncertain.'
                    else:
                        usable = [d for d in days if d <= deadline and (after is None or boundary(d, p['timezone']) >= after)]
                        available = sum(free[uid][d] for d in usable)
                        effort = data[effort_field]
                        c.update(available_minutes=available, shortfall_minutes=max(0, effort-available))
                        if available < effort:
                            c['reason'] = 'Not enough recorded capacity before the task deadline or end of this window.'
                            continue
                        remaining, allocation = effort, []
                        # A zero lower bound still needs a day: a lower estimate is
                        # not proof that an uncompleted task takes no working time.
                        if effort == 0:
                            usable = [d for d in usable if free[uid][d] > 0]
                            if not usable:
                                c['reason'] = 'No working day available for the lower-bound scenario.'
                                continue
                            allocation = [{'day': usable[0].isoformat(), 'minutes': 0}]
                        for d in usable:
                            if remaining <= 0:
                                break
                            minutes = min(remaining, free[uid][d])
                            if minutes:
                                allocation.append({'day': d.isoformat(), 'minutes': minutes})
                                remaining -= minutes
                        finish_day = date.fromisoformat(allocation[-1]['day'])
                        finish = boundary(finish_day+timedelta(days=1), p['timezone'])
                        c.update(fits=True, start=allocation[0]['day'], end=allocation[-1]['day'], timezone=p['timezone'],
                                 daily=allocation, reason='Role/skills match; recorded capacity covers this estimate after existing commitments.')
                        eligible.append((finish, sum(v['minutes'] for v in allocation), uid, c))
                if not eligible:
                    row['reason'] = 'No eligible member fits the recorded constraints. Review skills, workload, scope or the date window.'
                    continue
                finish, _, uid, best = min(eligible, key=lambda x: (x[0], x[1], x[2]))
                row.update(status='Proposed', user_id=uid, name=best['name'], start=best['start'], end=best['end'],
                           timezone=best['timezone'], daily=best['daily'], effort_minutes=data[effort_field],
                           reason=best['reason'])
                finishes[tid] = finish
                for entry in best['daily']:
                    free[uid][date.fromisoformat(entry['day'])] -= entry['minutes']
        return [result[tid] for tid in selected]

    return {
        'start': start.isoformat(), 'end': end.isoformat(), 'generated_at': timestamp,
        'upper_estimate': run('remaining_max_minutes'), 'lower_estimate': run('remaining_min_minutes'),
        'other_unassigned_tasks': sum(t['status'] != 'Done' and not t['assignee_id'] and t['id'] not in chosen for t in tasks.values()),
        'notes': [
            'Preview only. No assignments, deadlines or reservations have been changed.',
            'Daily greedy scenarios use recorded effort ranges; they are not optimal schedules or delivery guarantees.',
            'All unfinished assigned work is held at its upper estimate before new work. Same-project reservations cover that workload once; excess reservations remain unavailable.',
            'Dates use each member’s timezone. Dependencies wait until the predecessor’s final local day ends in UTC; same-day handoffs are not assumed.',
            'Lower and upper scenarios are recalculated independently and can recommend different people. Other unassigned work is not presumed staffed.',
            'Existing YYYY-MM-DD task deadlines constrain each scenario and stay unchanged. Other deadline wording needs clarification. The selected end date is a planning horizon, not an approved commitment.',
        ],
    }
