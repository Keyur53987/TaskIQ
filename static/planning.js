'use strict';
// This view shares the app's authenticated API client, never a separate token store.
window.createPlanningView = ({api, report}) => {
    let epoch = 0, fieldId = 0;
    const root = document.getElementById('planning-root');
    const node = (tag, text, cls) => { const n = document.createElement(tag); if (text) n.textContent = text; if (cls) n.className = cls; return n; };
    const split = text => text.split(/[,\n]/).map(s => s.trim()).filter(Boolean);
    const hours = minutes => minutes === null ? 'Unknown' : `${Math.round(minutes / 60 * 100) / 100} h`;
    function field(form, name, label, value = '', type = 'text', choices = null) {
        const wrap = node('div'), lab = node('label', label), input = node(choices ? 'select' : type === 'textarea' ? 'textarea' : 'input');
        input.name = name; input.id = `planning-${name}-${++fieldId}`; lab.htmlFor = input.id;
        if (choices) { choices.forEach(([v, t]) => input.add(new Option(t, v))); }
        else if (type !== 'textarea') input.type = type;
        if (type === 'number') { input.min = '0'; input.step = 'any'; }
        if (!choices && ['text','textarea'].includes(type)) input.maxLength = 4000;
        input.value = value ?? '';
        if (choices?.length && input.selectedIndex < 0) input.selectedIndex = 0;
        wrap.append(lab, input); form.append(wrap); return input;
    }
    function form(parent, title, editable, save) {
        const section = node('section', '', 'card planning-section'), heading = node('h2', title), f = node('form'), controls = node('fieldset');
        controls.disabled = !editable; f.append(controls); section.append(heading, f); parent.append(section);
        const submit = node('button', 'Save', 'btn primary'); submit.type = 'submit';
        f.addEventListener('submit', async event => {
            event.preventDefault(); const current = epoch; submit.disabled = true;
            try {
                const values = Object.fromEntries(new FormData(f));
                f.querySelectorAll('select[multiple]').forEach(el => { values[el.name] = Array.from(el.selectedOptions).map(o => o.value).join(','); });
                await save(values); if (epoch === current) report(`${title} saved.`);
            }
            catch (error) { if (epoch === current) report(error.message); }
            finally { submit.disabled = false; }
        });
        return {section, controls, finish: () => { if (editable) controls.append(submit); }};
    }
    return {
        reset() { epoch++; root.replaceChildren(); },
        async open({workspaceId, projectId, role, userId}) {
            const current = ++epoch, valid = () => current === epoch;
            root.replaceChildren(node('p', 'Loading project and team context…'));
            const pbase = `/api/projects/${encodeURIComponent(projectId)}`, wbase = `/api/workspaces/${encodeURIComponent(workspaceId)}`;
            async function meetingChoices() {
                const rows=[]; let before='';
                do {
                    const result=await api(`${pbase}/meetings?${new URLSearchParams({limit:50,...(before ? {before} : {})})}`);
                    rows.push(...result.meetings); before=result.next_cursor;
                } while (before && valid() && rows.length<200);
                return rows;
            }
            const [context, requirements, people, estimates, projects, meetings] = await Promise.all([
                api(`${pbase}/context`), api(`${pbase}/requirements`), api(`${wbase}/planning-team`), api(`${pbase}/estimates`), api(`${wbase}/projects`), meetingChoices()
            ]);
            if (!valid()) return;
            root.replaceChildren(node('p', 'Build the context for a realistic delivery plan. Estimates and reservations are entered by the team; AI planning and automatic assignment come in later phases.', 'muted'));
            const editable = ['Admin', 'Member'].includes(role);
            let contextVersion = context.version;
            const pf = form(root, 'Project overview', editable, async values => {
                const milestones = values.milestones.split('\n').filter(s => s.trim()).map(line => {
                    const i = line.lastIndexOf('|'); if (i < 1) throw new Error('Use Milestone title | YYYY-MM-DD on each line.');
                    return {title: line.slice(0, i).trim(), target_date: line.slice(i+1).trim()};
                });
                const result = await api(`${pbase}/context`, {method: 'PUT', body: {version: contextVersion, data: {...values, stack: split(values.stack), milestones}}});
                if (valid()) contextVersion = result.version;
            });
            const pc = pf.controls, d = context.data;
            field(pc, 'client', 'Client', d.client); field(pc, 'goals', 'Project goals', d.goals, 'textarea');
            field(pc, 'intended_users', 'Intended users', d.intended_users, 'textarea');
            field(pc, 'product_type', 'Product', d.product_type, 'text', ['New','Existing'].map(x => [x,x]));
            field(pc, 'architecture', 'Existing architecture / design context', d.architecture, 'textarea');
            field(pc, 'stack', 'Technology stack (comma separated)', d.stack.join(', '));
            field(pc, 'constraints', 'Constraints', d.constraints, 'textarea');
            field(pc, 'priority', 'Priority', d.priority, 'text', ['High','Medium','Low'].map(x => [x,x]));
            field(pc, 'milestones', 'Target milestones: title | YYYY-MM-DD (one per line; targets are not commitments)', d.milestones.map(m => `${m.title} | ${m.target_date}`).join('\n'), 'textarea');
            pf.finish();

            const rs = node('section', '', 'card planning-section'); rs.append(node('h2','Requirements'));
            root.append(rs);
            const requirementSelect = field(rs, 'requirement-choice', 'Select requirement', '', 'text', [['','New requirement'], ...requirements.map(r => [r.id, `${r.data.title} · ${r.data.status}`])]);
            const requirementEditor = node('div'); rs.append(requirementEditor);
            function editRequirement() {
                requirementEditor.replaceChildren(); const selected = requirements.find(r => r.id === requirementSelect.value);
                const rid = selected?.id || crypto.randomUUID(); let version = selected?.version || 0;
                const data = selected?.data || {title:'', outcome:'', acceptance:'', assumptions:'', questions:'', source_note:'', depends_on:[], status:'Proposed'};
                const rf = form(requirementEditor, 'Requirement details', editable, async values => {
                    const result = await api(`${pbase}/requirements/${rid}`, {method:'PUT', body:{version, data:{...values, depends_on: split(values.depends_on), requested_date:values.requested_date || null, source_meeting_id:values.source_meeting_id || null}}});
                    if (!valid()) return;
                    version = result.version; const i = requirements.findIndex(r => r.id === rid);
                    if (i < 0) { requirements.push(result); requirementSelect.add(new Option(`${result.data.title} · ${result.data.status}`,rid)); }
                    else { requirements[i] = result; requirementSelect.selectedOptions[0].textContent = `${result.data.title} · ${result.data.status}`; }
                    requirementSelect.value = rid;
                });
                field(rf.controls,'title','Requirement title',data.title).required = true;
                field(rf.controls,'outcome','Desired outcome',data.outcome,'textarea');
                field(rf.controls,'acceptance','Acceptance conditions',data.acceptance,'textarea');
                field(rf.controls,'assumptions','Assumptions',data.assumptions,'textarea');
                field(rf.controls,'questions','Open questions',data.questions,'textarea');
                field(rf.controls,'source_note','Source / client context',data.source_note,'textarea');
                field(rf.controls,'source_meeting_id','Source meeting (optional)',data.source_meeting_id || '', 'text', [['','No meeting source'],...meetings.map(m=>[m.id,`${m.title} · ${m.meeting_date}`])]);
                field(rf.controls,'status','Scope status',data.status,'text',['Proposed','Approved','Out of scope','Archived'].map(x=>[x,x]));
                field(rf.controls,'requested_date','Client requested date (not a committed date)',data.requested_date,'date');
                const deps = field(rf.controls,'depends_on','Prerequisite requirements (select multiple)', '', 'text', requirements.filter(r=>r.id!==rid).map(r=>[r.id,r.data.title]));
                deps.multiple=true; deps.size=4; Array.from(deps.options).forEach(o=>{o.selected=data.depends_on.includes(o.value);});
                rf.finish();
            }
            requirementSelect.addEventListener('change',editRequirement); editRequirement();

            const ts = node('section','','card planning-section'); ts.append(node('h2','Team profiles and working calendars')); root.append(ts);
            const personSelect = field(ts,'person-choice','Team member',userId,'text',people.map(p=>[p.id,p.name]));
            const teamEditor = node('div'); ts.append(teamEditor);
            function editPerson() {
                teamEditor.replaceChildren(); const person = people.find(p=>p.id===personSelect.value); if (!person) return;
                let version = person.version;
                const tf = form(teamEditor,'Planning profile',role==='Admin' || (role==='Member' && person.id===userId),async values=>{
                    const calendar = split(values.weekly_minutes).map(x => Math.round(Number(x)*60));
                    const result = await api(`${wbase}/planning-team/${person.id}`,{method:'PUT',body:{version,data:{...values,skills:split(values.skills),weekly_minutes:calendar,time_off:split(values.time_off)}}});
                    if (!valid()) return;
                    version=result.version; Object.assign(person,result); profileStatus.textContent='Declared calendar and skills; no automatic performance score.'; await loadCapacity();
                });
                const profileStatus=node('p',person.version ? 'Declared calendar and skills; no automatic performance score.' : 'Calendar not configured. Zeroes are placeholders; save an explicit working calendar.','muted');
                tf.section.append(profileStatus);
                field(tf.controls,'delivery_role','Delivery role (e.g. Frontend SDE)',person.data.delivery_role);
                field(tf.controls,'skills','Skills (comma separated)',person.data.skills.join(', '));
                field(tf.controls,'experience','Relevant experience',person.data.experience,'textarea');
                field(tf.controls,'timezone','IANA timezone',person.data.timezone);
                field(tf.controls,'weekly_minutes','Working hours: Mon, Tue, Wed, Thu, Fri, Sat, Sun',person.data.weekly_minutes.map(m=>m/60).join(', '));
                field(tf.controls,'time_off','Full-day leave: YYYY-MM-DD (comma separated)',person.data.time_off.join(', '),'textarea'); tf.finish();
            }
            personSelect.addEventListener('change',editPerson); editPerson();

            const es = node('section','','card planning-section'); es.append(node('h2','Task effort and dependencies'),node('p','Remaining effort is a range, not a schedule. Estimates older than seven days are flagged. Task dependencies stay within this project.','muted')); root.append(es);
            const taskSelect = field(es,'task-choice','Task','','text',estimates.map(t=>[String(t.task_id),`#${t.task_id} ${t.description.slice(0,100)} · ${t.status}`]));
            const estimateEditor = node('div'); es.append(estimateEditor);
            function editEstimate() {
                estimateEditor.replaceChildren(); const task = estimates.find(t=>String(t.task_id)===taskSelect.value);
                if (!task) { estimateEditor.append(node('p','Create project tasks to record their remaining effort.')); return; }
                let version=task.version; const data=task.data || {required_role:'',required_skills:[],depends_on:[],rationale:''};
                const ef=form(estimateEditor,'Remaining effort',editable,async values=>{
                    if (values.minimum==='' || values.maximum==='') throw new Error('Enter both estimate bounds; missing effort must remain unknown.');
                    const result=await api(`${pbase}/estimates/${task.task_id}`,{method:'PUT',body:{version,data:{remaining_min_minutes:Math.round(Number(values.minimum)*60),remaining_max_minutes:Math.round(Number(values.maximum)*60),required_role:values.required_role,required_skills:split(values.required_skills),rationale:values.rationale,depends_on:split(values.depends_on).map(Number)}}});
                    if (!valid()) return; version=result.version; Object.assign(task,result); estimateStatus.textContent=`Last estimate: ${new Date(result.updated_at*1000).toLocaleString()}`; await loadCapacity();
                });
                const estimateStatus=node('p',task.updated_at ? `Last estimate: ${new Date(task.updated_at*1000).toLocaleString()}` : 'No estimate: workload is unknown.','muted');
                ef.section.append(estimateStatus);
                field(ef.controls,'minimum','Minimum remaining hours',data.remaining_min_minutes == null ? '' : data.remaining_min_minutes/60,'number');
                field(ef.controls,'maximum','Maximum remaining hours',data.remaining_max_minutes == null ? '' : data.remaining_max_minutes/60,'number');
                field(ef.controls,'required_role','Required role',data.required_role);
                field(ef.controls,'required_skills','Required skills (comma separated)',data.required_skills.join(', '));
                const deps=field(ef.controls,'depends_on','Prerequisite tasks (select multiple)','','text',estimates.filter(t=>t.task_id!==task.task_id).map(t=>[String(t.task_id),t.description.slice(0,120)]));
                deps.multiple=true; deps.size=4; Array.from(deps.options).forEach(o=>{o.selected=data.depends_on.includes(Number(o.value));});
                field(ef.controls,'rationale','Estimate basis / uncertainty',data.rationale,'textarea'); ef.finish();
            }
            taskSelect.addEventListener('change',editEstimate); editEstimate();

            const cs=node('section','','card planning-section'); cs.append(node('h2','Cross-project capacity')); root.append(cs);
            const today=new Date().toLocaleDateString('en-CA');
            const start=field(cs,'capacity-start','From (inclusive)',today,'date'), end=field(cs,'capacity-end','Through (inclusive)',today,'date');
            const refresh=node('button','Refresh capacity','btn secondary'); refresh.type='button'; cs.append(refresh);
            const capacityContent=node('div'); cs.append(capacityContent);
            let snapshot=null, capacityRequest=0;
            async function loadCapacity() {
                const seq=++capacityRequest;
                const result=await api(`${wbase}/capacity?${new URLSearchParams({start:start.value,end:end.value})}`);
                if (!valid() || seq!==capacityRequest) return;
                snapshot=result; capacityContent.replaceChildren(node('p',result.note,'muted'),node('p',`${result.unassigned_tasks} unfinished tasks have no assigned teammate.`, 'review-warning'));
                result.members.forEach(m=>{
                    const card=node('article','','meeting-card'); card.append(node('h3',`${m.name} · ${m.delivery_role || 'Role not set'}`));
                    card.append(node('p',`${m.timezone || 'No calendar'} · Calendar: ${hours(m.calendar_minutes)} · Reserved: ${hours(m.reserved_minutes)} · Unreserved: ${hours(m.calendar_minutes===null ? null : m.calendar_minutes-m.reserved_minutes)}`));
                    card.append(node('p',`${m.unfinished_tasks} unfinished tasks · ${m.unknown_estimate_tasks} without estimates${m.stale_estimates ? ' · Stale estimates need review' : ''}`, 'review-warning'));
                    m.project_workload.forEach(p=>card.append(node('p',`${p.project_name}: ${hours(p.remaining_min_minutes)}–${hours(p.remaining_max_minutes)} known remaining effort; ${p.unknown_estimate_tasks} tasks without estimates. Effort is not date-scheduled.`, 'muted')));
                    const list=node('ul'); m.reservations.filter(r=>r.minutes>0).forEach(r=>list.append(node('li',`${r.day}: ${r.project_name} · ${hours(r.minutes)}`))); card.append(list);
                    if (m.daily.some(d=>d.unreserved_minutes!==null && d.unreserved_minutes<0)) card.append(node('p','Overbooked on one or more days.','review-warning'));
                    const details=node('details'); details.append(node('summary','Daily availability'));
                    m.daily.forEach(d=>details.append(node('p',`${d.day}${d.time_off ? ' · Leave' : ''} · Calendar ${hours(d.calendar_minutes)} · Reserved ${hours(d.reserved_minutes)} · Unreserved ${hours(d.unreserved_minutes)}`))); card.append(details); capacityContent.append(card);
                });
                reservationChanged();
            }
            refresh.addEventListener('click',()=>loadCapacity().catch(e=>{ if(valid()) report(e.message); }));
            let reservationChanged=()=>{};
            if (role==='Admin') {
                let reservationVersion=0;
                const af=form(cs,'Reserve project capacity',true,async values=>{
                    if (!snapshot || values.day < snapshot.start || values.day > snapshot.end) throw new Error('Load capacity for the reservation date first.');
                    await api(`${wbase}/reservations/${values.user_id}/${values.project_id}/${values.day}`,{method:'PUT',body:{version:reservationVersion,minutes:Math.round(Number(values.hours)*60)}});
                    if (valid()) await loadCapacity();
                });
                af.section.append(node('p','These are project time budgets, not additional task effort. Set zero to release a reservation. Overbooking remains visible rather than silently moving commitments.','muted'));
                const ap=field(af.controls,'user_id','Member','','text',people.map(p=>[p.id,p.name]));
                const aj=field(af.controls,'project_id','Project',projectId,'text',projects.map(p=>[p.id,p.name]));
                const ad=field(af.controls,'day','Local working date',today,'date');
                const ah=field(af.controls,'hours','Reserved hours',0,'number'); ah.max='24'; ah.required=true;
                reservationChanged=()=>{ const r=snapshot?.members.find(m=>m.id===ap.value)?.reservations.find(r=>r.project_id===aj.value && r.day===ad.value); reservationVersion=r?.version || 0; ah.value=(r?.minutes || 0)/60; };
                [ap,aj,ad].forEach(el=>el.addEventListener('change',reservationChanged)); af.finish();
            }
            await loadCapacity();
        }
    };
};
