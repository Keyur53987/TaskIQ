'use strict';
window.createAllocationView = ({api, report}) => {
    const root = document.getElementById('allocation-root');
    let epoch = 0;
    const el = (tag, text = '', cls = '') => { const n = document.createElement(tag); n.textContent = text; if (cls) n.className = cls; return n; };
    const hours = n => n === null ? 'Unknown' : `${Math.round(n / 60 * 100) / 100} h`;
    const title = task => task.description.split('\n')[0];
    return {
        reset() { epoch++; root.replaceChildren(); },
        async open({projectId}) {
            const current = ++epoch, valid = () => current === epoch;
            const base = `/api/projects/${encodeURIComponent(projectId)}`;
            root.replaceChildren(el('p', 'Loading tasks and estimates…'));
            const tasks = await api(base + '/estimates');
            if (!valid()) return;
            root.replaceChildren(el('p', 'Compare owner and date recommendations using skills and recorded workload across projects. This preview makes no changes.', 'muted'));
            const form = el('form', '', 'card planning-section'); root.append(form);
            const localDate = d => `${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,'0')}-${String(d.getDate()).padStart(2,'0')}`;
            const first = new Date(), last = new Date(); last.setDate(first.getDate() + 13);
            for (const [name, title, value] of [['start', 'Start date', localDate(first)], ['end', 'Requested end date', localDate(last)]]) {
                const label = el('label', title), input = el('input'); input.type = 'date'; input.name = name; input.id = `allocation-${name}`;
                label.htmlFor = input.id; input.required = true; input.value = value; form.append(label, input);
            }
            const label = el('label', 'Select up to 40 tasks (existing assignments are kept unchanged)'), select = el('select');
            select.multiple = true; select.size = 8; select.name = 'tasks'; select.id = 'allocation-tasks'; label.htmlFor = select.id;
            tasks.filter(t => t.status !== 'Done').forEach(t => {
                const estimate = t.data ? `${hours(t.data.remaining_min_minutes)}–${hours(t.data.remaining_max_minutes)}` : 'Estimate missing';
                select.add(new Option(`#${t.task_id} ${title(t)} · ${estimate}`, String(t.task_id)));
            });
            Array.from(select.options).forEach(o => { o.selected = false; });
            const submit = el('button', 'Compare allocations', 'btn primary'); submit.type = 'submit';
            form.append(label, select, el('p', 'Use Ctrl/Cmd or Shift to select multiple tasks. Dates use each teammate’s local calendar; existing task deadlines also apply.', 'muted'), submit);
            const output = el('div'); root.append(output);
            form.addEventListener('submit', async event => {
                event.preventDefault(); submit.disabled = true;
                try {
                    const task_ids = Array.from(select.selectedOptions).map(o => Number(o.value));
                    if (!task_ids.length || task_ids.length > 40) throw new Error('Select between 1 and 40 tasks.');
                    const result = await api(base + '/allocation/preview', {method: 'POST', body: {start: form.elements.start.value, end: form.elements.end.value, task_ids}});
                    if (!valid()) return;
                    output.replaceChildren();
                    output.append(el('h2', `Preview: ${result.start} → ${result.end}`), el('p', `Generated ${new Date(result.generated_at * 1000).toLocaleString()}. Recalculate after changing workload or calendars.`, 'muted'));
                    const assumptions = el('details', '', 'card planning-section'); assumptions.append(el('summary', 'How to read these scenarios'));
                    for (const note of result.notes) assumptions.append(el('p', note, 'muted'));
                    output.append(assumptions);
                    if (result.other_unassigned_tasks) output.append(el('p', `${result.other_unassigned_tasks} other unfinished tasks have no assigned teammate. Their eventual staffing may change this result.`));
                    for (const [key, heading] of [['upper_estimate', 'Upper effort scenario'], ['lower_estimate', 'Lower effort scenario']]) {
                        const section = el('section', '', 'card planning-section'); section.append(el('h2', heading)); output.append(section);
                        for (const row of result[key]) {
                            const task = tasks.find(t => t.task_id === row.task_id), card = el('article', '', 'card');
                            card.append(el('h3', `#${row.task_id} ${task ? title(task) : ''}`));
                            if (row.status === 'Proposed') card.append(el('p', `${row.name} · ${row.start} → ${row.end} (${row.timezone}) · ${hours(row.effort_minutes)}`));
                            else card.append(el('p', 'Needs a decision before scheduling'));
                            card.append(el('p', row.reason));
                            const details = el('details'); details.append(el('summary', 'Compare teammates'));
                            const list = el('ul'); details.append(list);
                            for (const c of row.candidates) list.append(el('li', `${c.name}: ${c.reason}${c.available_minutes === null ? '' : ` Available: ${hours(c.available_minutes)}; shortfall: ${hours(c.shortfall_minutes)}.`}`));
                            card.append(details); section.append(card);
                        }
                    }
                } catch (error) { if (valid()) report(error.message); }
                finally { submit.disabled = false; }
            });
        }
    };
};
