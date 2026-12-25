"""Optional local UI QA: run with Python that has Playwright and Chromium installed.

Starts only a temporary local test instance. No Google credentials or auth bypass routes.
"""
import json
import os
from pathlib import Path
import secrets
import subprocess
import time
import urllib.request
import uuid

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "test-results"
OUT.mkdir(exist_ok=True)
PYTHON = ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
database_path = OUT / ("browser-" + uuid.uuid4().hex + ".db")
env = dict(os.environ, APP_ENV="test", APP_URL="http://127.0.0.1:8765", DATABASE_URL="sqlite:///" + str(database_path), GOOGLE_CLIENT_ID="", GOOGLE_CLIENT_SECRET="", AI_ENABLED="false")
subprocess.run([str(PYTHON), "-m", "alembic", "upgrade", "head"], cwd=ROOT, env=env, check=True)
token = secrets.token_urlsafe(32)
env["TEST_SESSION"] = token
seed = """
import os,secrets
from database import SessionLocal,User,LoginSession
from security import digest,now
with SessionLocal.begin() as db:
    u=User(google_sub='browser-test',email='qa@example.com',name='QA Admin')
    db.add(u);db.flush()
    db.add(LoginSession(token_hash=digest(os.environ['TEST_SESSION']),user_id=u.id,csrf=secrets.token_urlsafe(32),expires_at=now()+3600))
"""
subprocess.run([str(PYTHON), "-c", seed], cwd=ROOT, env=env, check=True)
log = open(OUT / "browser-server.log", "w", encoding="utf8")
server = subprocess.Popen([str(PYTHON), "-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", "8765", "--no-access-log"], cwd=ROOT, env=env, stdout=log, stderr=log, creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
try:
    for _ in range(60):
        try:
            urllib.request.urlopen(env["APP_URL"] + "/health/ready", timeout=1)
            break
        except Exception:
            if server.poll() is not None: raise RuntimeError("QA server exited; inspect browser-server.log")
            time.sleep(.25)
    else:
        raise RuntimeError("QA server did not start")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1440, "height": 1000})
        context.add_cookies([{"name": "taskiq_session", "value": token, "url": env["APP_URL"]}])
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(env["APP_URL"])
        page.locator("#application").wait_for(state="visible")
        page.get_by_text("Workspace & account settings", exact=True).click()
        page.locator("#workspace-name").fill("Delivery team")
        page.locator("#workspace-form button").click()
        page.locator("#role-label").filter(has_text="Admin").wait_for()
        page.locator("#project-name").fill("Client launch")
        page.locator("#project-form button").click()
        page.locator("#project-content").wait_for(state="visible")
        page.locator("#new-task").click()
        page.locator("#edit-description").fill('<img src=x onerror="alert(1)"> Review authentication')
        page.locator("#edit-assignee").select_option(label="QA Admin")
        page.locator("#edit-form button[type=submit], #edit-form button:not([type])").first.click()
        page.locator("#task-list .task-card").wait_for()
        assert page.locator("#task-list .task-desc").inner_text().startswith("<img")
        assert page.locator("#task-list img").count() == 0
        page.locator("#invite-email").fill("teammate@example.com")
        page.locator("#invite-role").select_option("Viewer")
        page.locator("#invite-form button").click()
        page.locator("#invite-result").wait_for(state="visible")
        assert "#invite=" in page.locator("#invite-link").input_value()
        page.get_by_text("Workspace & account settings", exact=True).click()
        page.screenshot(path=str(OUT / "phase1-desktop.png"), full_page=True)
        page.locator('[data-tab="tab-kanban"]').click()
        assert page.locator('.kanban-col[data-status="To Do"] .task-card').count() == 1
        page.set_viewport_size({"width": 390, "height": 844})
        page.locator('[data-tab="tab-list"]').click()
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        page.screenshot(path=str(OUT / "phase1-mobile.png"), full_page=True)
        page.set_viewport_size({"width": 1440, "height": 1000})
        page.locator('#open-meetings').click()
        page.locator('#meeting-title').fill('Launch review')
        source = '🚀 Notes. Aman will update the guide by Friday.\nSarah will check the login flow.'
        page.locator('#transcript-file').set_input_files({'name': 'meeting.vtt', 'mimeType': 'text/vtt', 'buffer': source.encode('utf8')})
        page.wait_for_function("value => document.getElementById('meeting-source').value === value", arg=source)
        page.locator('#save-meeting').click()
        try:
            page.locator('#meeting-detail-title').filter(has_text='Launch review').wait_for(timeout=10000)
        except Exception:
            print('Meeting UI diagnostic:', page.evaluate("({notice:document.getElementById('notice').textContent,title:document.getElementById('meeting-detail-title').textContent,classes:document.getElementById('meeting-detail').className,active:[...document.querySelectorAll('.tab-content.active')].map(el=>el.id)})"))
            print('Browser errors:', errors)
            page.screenshot(path=str(OUT / 'phase2-failure.png'), full_page=True)
            raise
        assert page.locator('#saved-source').text_content() == source
        assert page.locator('#extract-proposals').is_hidden()  # Manual review works with AI off.
        page.locator('#new-proposal').click()
        page.locator('#manual-description').fill('Update the guide')
        page.locator('#manual-quote').fill('Aman will update the guide by Friday.')
        page.locator('#manual-due').fill('Friday')
        page.locator('#save-proposal').click()
        pending = page.locator('.proposal-card').filter(has_text='Pending')
        pending.wait_for()
        assert 'Missing owner' in pending.locator('.review-warning').inner_text()
        assert 'Deadline needs clarification' in pending.locator('.review-warning').inner_text()
        pending.get_by_role('button', name='Highlight in saved source').click()
        assert page.locator('#saved-source mark').inner_text() == 'Aman will update the guide by Friday.'
        pending.locator('[name=description]').fill('Review the onboarding guide')
        pending.locator('[name=due_date]').fill('2026-11-06')
        pending.locator('[name=assignee_id]').select_option(label='QA Admin')
        pending.get_by_role('button', name='Accept task', exact=True).click()
        page.locator('.proposal-card').filter(has_text='Accepted').wait_for()
        page.locator('#new-proposal').click()
        page.locator('#manual-description').fill('Check login flow')
        page.locator('#manual-quote').fill('Sarah will check the login flow.')
        page.locator('#save-proposal').click()
        page.locator('.proposal-card').filter(has_text='Pending').get_by_role('button', name='Reject', exact=True).click()
        page.locator('.proposal-card').filter(has_text='Rejected').wait_for()
        page.screenshot(path=str(OUT / 'phase2-desktop.png'), full_page=True)
        page.locator('[data-tab=tab-list]').click()
        assert page.locator('#task-list .task-card').count() == 2
        sourced = page.locator('#task-list .task-card').filter(has_text='Review the onboarding guide')
        with page.expect_response(lambda response: '/meetings/' in response.url and response.request.method == 'GET'):
            sourced.get_by_role('button', name='Source: Launch review').click()
        page.locator('.proposal-card').filter(has_text='Accepted').wait_for()
        page.locator('#saved-source mark').wait_for()
        assert page.locator('#saved-source mark').inner_text() == 'Aman will update the guide by Friday.'
        page.set_viewport_size({'width': 390, 'height': 844})
        assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
        page.screenshot(path=str(OUT / 'phase2-mobile.png'), full_page=True)
        page.set_viewport_size({'width':1440,'height':1000})
        page.locator('[data-tab=tab-planning]').click()
        page.get_by_role('heading',name='Cross-project capacity',exact=True).wait_for()
        overview=page.get_by_role('heading',name='Project overview',exact=True).locator('..')
        overview.get_by_label('Client',exact=True).fill('Acme client')
        overview.get_by_label('Project goals',exact=True).fill('Customers can track orders')
        with page.expect_response(lambda r:'/context' in r.url and r.request.method=='PUT'):
            overview.get_by_role('button',name='Save',exact=True).click()
        req=page.get_by_role('heading',name='Requirement details',exact=True).locator('..')
        req.get_by_label('Requirement title',exact=True).fill('Order tracking')
        req.get_by_label('Desired outcome',exact=True).fill('Customers can see delivery status')
        req.get_by_label('Acceptance conditions',exact=True).fill('Only the order owner can access it')
        with page.expect_response(lambda r:'/requirements/' in r.url and r.request.method=='PUT'):
            req.get_by_role('button',name='Save',exact=True).click()
        team=page.get_by_role('heading',name='Planning profile',exact=True).locator('..')
        team.get_by_label('Delivery role (e.g. Frontend SDE)',exact=True).fill('Frontend SDE')
        team.get_by_label('Skills (comma separated)',exact=True).fill('React, JavaScript')
        team.get_by_label('IANA timezone',exact=True).fill('Asia/Kolkata')
        team.get_by_label('Working hours: Mon, Tue, Wed, Thu, Fri, Sat, Sun',exact=True).fill('8, 8, 8, 8, 8, 0, 0')
        with page.expect_response(lambda r:'/capacity?' in r.url):
            team.get_by_role('button',name='Save',exact=True).click()
        effort=page.get_by_role('heading',name='Remaining effort',exact=True).locator('..')
        effort.get_by_label('Minimum remaining hours',exact=True).fill('2')
        effort.get_by_label('Maximum remaining hours',exact=True).fill('4')
        with page.expect_response(lambda r:'/capacity?' in r.url):
            effort.get_by_role('button',name='Save',exact=True).click()
        page.get_by_label('From (inclusive)',exact=True).fill('2026-12-14')
        page.get_by_label('Through (inclusive)',exact=True).fill('2026-12-14')
        with page.expect_response(lambda r:'/capacity?' in r.url):
            page.get_by_role('button',name='Refresh capacity',exact=True).click()
        allocation=page.get_by_role('heading',name='Reserve project capacity',exact=True).locator('..')
        allocation.get_by_label('Local working date',exact=True).fill('2026-12-14')
        allocation.get_by_label('Reserved hours',exact=True).fill('4')
        with page.expect_response(lambda r:'/capacity?' in r.url):
            allocation.get_by_role('button',name='Save',exact=True).click()
        page.wait_for_function("document.getElementById('planning-root').textContent.includes('Reserved: 4 h')")
        assert 'Unreserved: 4 h' in page.locator('#planning-root').inner_text()
        page.screenshot(path=str(OUT/'phase3-desktop.png'),full_page=True)
        page.set_viewport_size({'width':390,'height':844})
        assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
        page.screenshot(path=str(OUT/'phase3-mobile.png'),full_page=True)
        with page.expect_response(lambda r:'/capacity?' in r.url):
            page.locator('#refresh-planning').click()
        assert page.get_by_label('Client',exact=True).input_value()=='Acme client'
        assert page.get_by_label('Select requirement',exact=True).locator('option').count()==2
        page.set_viewport_size({'width':1440,'height':1000})
        page.locator('#open-delivery').click()
        page.get_by_text('Start a delivery plan',exact=True).click()
        page.get_by_label('Plan title',exact=True).fill('Order delivery')
        page.get_by_label('Client request / project brief (leave blank when selecting a meeting)',exact=True).fill('Customers should be able to track their orders.')
        with page.expect_response(lambda r:r.url.endswith('/plans') and r.request.method=='POST'):
            page.get_by_role('button',name='Create draft',exact=True).click()
        page.get_by_role('button',name='Generate requirements',exact=True).wait_for()
        assert page.get_by_role('button',name='Generate requirements',exact=True).is_disabled()
        # Seed only the test DB with a provider result. No live AI calls or bypass endpoint.
        plan_seed='''
from sqlalchemy import select
from database import SessionLocal,DeliveryPlan
from routers.delivery import audit
from delivery_schema import PlanData
with SessionLocal.begin() as db:
    p=db.scalar(select(DeliveryPlan).where(DeliveryPlan.title=='Order delivery'))
    p.data=PlanData.model_validate({
      'requirements':[{'key':'R1','title':'Order tracking','outcome':p.source_text,'acceptance':'Customers only see their own orders','basis':'Explicit','source_quote':p.source_text}],
      'tasks':[{'key':'T1','title':'Build tracking screen','description':'Show authorized order status','acceptance':'Loading, failure and current state are visible','requirement_keys':['R1'],'required_role':'Frontend SDE','required_skills':['JavaScript'],'remaining_min_minutes':120,'remaining_max_minutes':240,'estimate_basis':'Existing component library','depends_on':[]}],
      'questions':[],'assumptions':['Existing order API is available']}).model_dump()
    p.status='Plan review';p.stage='tasks';p.version+=1;audit(db,p,p.created_by)
'''
        subprocess.run([str(PYTHON),'-c',plan_seed],cwd=ROOT,env=env,check=True)
        with page.expect_response(lambda r:'/plans/' in r.url and r.request.method=='GET'):
            page.get_by_role('button',name='Refresh this plan',exact=True).click()
        page.get_by_label('Engineering work',exact=True).fill('Show the authorized order status with accessible feedback')
        with page.expect_response(lambda r:'/plans/' in r.url and r.request.method=='PUT'):
            page.get_by_role('button',name='Save review edits',exact=True).click()
        page.get_by_label('I reviewed the assumptions, open questions and provisional estimates',exact=True).check()
        with page.expect_response(lambda r:r.url.endswith('/publish')):
            page.get_by_role('button',name='Approve and publish tasks',exact=True).click()
        page.get_by_text('1 linked tasks currently exist on the project board. Review their required roles and effort under Project & team.',exact=True).wait_for()
        assert page.get_by_role('button',name='Connect Google Meet',exact=True).is_disabled()
        page.get_by_role('button',name='Review history',exact=True).click()
        page.get_by_role('heading',name='Plan history',exact=True).wait_for()
        page.get_by_role('button',name='Read revision',exact=True).first.click()
        page.get_by_role('heading',name='Requirements and work in this revision',exact=True).wait_for()
        page.screenshot(path=str(OUT/'phase4-desktop.png'),full_page=True)
        page.set_viewport_size({'width':390,'height':844})
        assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
        page.screenshot(path=str(OUT/'phase4-mobile.png'),full_page=True)
        with page.expect_response(lambda r:'/tasks?' in r.url):
            page.locator('[data-tab=tab-list]').click()
        planned=page.locator('#task-list .task-card').filter(has_text='Build tracking screen')
        planned.wait_for()
        planned.get_by_role('button',name='View delivery plan',exact=True).click()
        page.get_by_text('1 linked tasks currently exist on the project board. Review their required roles and effort under Project & team.',exact=True).wait_for()
        allocation_seed = """
from sqlalchemy import select
from database import SessionLocal, User, Membership, TeamProfile, Project
from security import now
with SessionLocal.begin() as db:
    project=db.scalar(select(Project).where(Project.name=='Client launch'))
    teammate=User(google_sub='allocation-qa',email='available@example.com',name='Available frontend engineer')
    db.add(teammate);db.flush()
    db.add(Membership(workspace_id=project.workspace_id,user_id=teammate.id,role='Member'));db.flush()
    db.add(TeamProfile(workspace_id=project.workspace_id,user_id=teammate.id,version=1,updated_at=now(),data={
        'delivery_role':'Frontend SDE','skills':['JavaScript'],'timezone':'UTC','weekly_minutes':[480]*5+[0,0]}))
"""
        subprocess.run([str(PYTHON),'-c',allocation_seed],cwd=ROOT,env=env,check=True)
        page.set_viewport_size({'width':1440,'height':1000})
        page.locator('[data-tab=tab-allocation]').click()
        page.get_by_role('button',name='Compare allocations',exact=True).wait_for()
        choice=page.locator('#allocation-tasks option').filter(has_text='Build tracking screen')
        page.locator('#allocation-tasks').select_option(choice.get_attribute('value'))
        page.locator('#allocation-start').fill('2027-01-04')
        page.locator('#allocation-end').fill('2027-01-08')
        with page.expect_response(lambda r:r.url.endswith('/allocation/preview')):
            page.get_by_role('button',name='Compare allocations',exact=True).click()
        page.get_by_role('heading',name='Upper effort scenario',exact=True).wait_for()
        assert 'Available frontend engineer' in page.locator('#allocation-root').inner_text()
        assert page.locator('#allocation-root img').count()==0
        page.screenshot(path=str(OUT/'phase5a-desktop.png'),full_page=True)
        page.set_viewport_size({'width':390,'height':844})
        assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
        page.screenshot(path=str(OUT/'phase5a-mobile.png'),full_page=True)
        page.locator("#logout").click()
        page.locator("#login-panel").wait_for(state="visible")
        assert page.locator("#application").is_hidden()
        assert not errors, errors
        browser.close()
    print("Browser smoke passed: Phase 1–3 regression, delivery draft/review/publication/history, plan provenance, configured-feature gates, allocation preview, desktop/mobile, logout")
finally:
    server.terminate()
    server.wait(timeout=15)
    log.close()
