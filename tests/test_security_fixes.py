"""BAROS-002: source permissions and recovery lifecycle, synthetic fixtures only."""
import asyncio
import importlib
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('DATABASE_URL', 'sqlite:///' + str(Path(tempfile.mkdtemp(prefix='baros002-test-')) / 'test.db'))
os.environ['BAROS_WORKER'] = '0'

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from baros.db import Base, engine, SessionLocal
from baros.models import Course, Organization
from baros.security import hash_password, verify_password
from baros.v2 import ai, ai_vision
from baros.v2.domain import digest, dump, now
from baros.v2.models import (
    Account, CourseSettings, DraftOrigin, Event, ImportedAssessment, Invite, Job,
    LoginSession, SourceFile, VenueMembership, VenueSettings,
)

module = importlib.import_module('baros.v2.app')
PASSWORD = 'synthetic-baros002-password'
NEW_PASSWORD = 'synthetic-baros002-new-password'
SOURCE_TEXT = 'SYNTHETIC_PRIVATE_SOURCE_CONTENT. Перед началом работы проверяем оборудование и заносим результат в журнал.'
SOURCE_NAME = 'SYNTHETIC_RESTRICTED_FILENAME.txt'
INVITE_BODY = {'name': 'Synthetic recovered', 'organization': 'Synthetic venue'}
COURSE = {'title': 'Synthetic course', 'positions': ['bartender'], 'quiz_size': 1,
          'lessons': [{'title': 'Правило', 'body': 'Перед подачей проверяют чистоту посуды.'}],
          'questions': [{'prompt': 'Что проверяют перед подачей?',
                         'choices': ['Чистоту посуды', 'Цвет стены', 'Погоду', 'Музыку'],
                         'correct_index': 0, 'explanation': 'В уроке сказано проверять чистоту посуды.',
                         'type': 'knowledge'}]}
PACKAGE = {'format': 'baros-package', 'version': 1, 'kind': 'course', 'course': COURSE}


class SecurityFixTests(unittest.TestCase):
    def setUp(self):
        # As with the repository's other suites, never use a connected client DB.
        # Fail closed for a non-local PostgreSQL URL or a database not named for tests.
        if engine.dialect.name == 'postgresql':
            self.assertIn(engine.url.host, ('localhost', '127.0.0.1', '::1'))
            self.assertIn('test', engine.url.database.lower())
        else:
            self.assertEqual(engine.dialect.name, 'sqlite')
            self.assertTrue(str(engine.url.database).startswith('/tmp/') or
                            'test' in Path(engine.url.database).name.lower() or
                            'ci' in Path(engine.url.database).name.lower())
        Base.metadata.drop_all(engine)
        self.client = TestClient(module.app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.clients = []
        self.addCleanup(self.close_clients)
        with SessionLocal() as db:
            first, second = Organization(name='Synthetic A'), Organization(name='Synthetic B')
            db.add_all([first, second]); db.flush()
            self.oid, self.other = first.id, second.id
            db.add_all([VenueSettings(organization_id=first.id, join_code='SYNTHETIC-A'),
                        VenueSettings(organization_id=second.id, join_code='SYNTHETIC-B')])
            self.accounts = {}
            password_hash = hash_password(PASSWORD)
            for name, role, oid, permissions in [
                ('owner', 'owner', None, {}),
                ('manager', 'manager', first.id, {}),
                ('limited', 'manager', first.id, {'uploads_manage': False, 'courses_manage': True}),
                ('worker', 'employee', first.id, {}),
                ('peer', 'employee', first.id, {}),
                ('foreign', 'manager', second.id, {}),
            ]:
                a = Account(name='Synthetic ' + name, login='qa-' + name, role=role,
                            organization_id=oid, positions_json='["bartender"]',
                            permissions_json=dump(permissions), password_hash=password_hash)
                db.add(a); db.flush(); self.accounts[name] = a.id
            db.add_all([VenueMembership(account_id=self.accounts['manager'], organization_id=self.oid),
                        VenueMembership(account_id=self.accounts['manager'], organization_id=self.other)])
            self.sources = {}
            for oid in [self.oid, self.other]:
                src = SourceFile(organization_id=oid, name=SOURCE_NAME, mime='text/plain',
                                 size=len(SOURCE_TEXT.encode()), text=SOURCE_TEXT,
                                 content=SOURCE_TEXT.encode(), positions_json='["bartender"]')
                db.add(src); db.flush(); self.sources[oid] = src.id
            db.commit()
        self.manager, self.manager_h = self.login('manager')
        self.limited, self.limited_h = self.login('limited')

    def close_clients(self):
        for client in self.clients:
            client.close()

    def login(self, name, password=PASSWORD, oid=None):
        c = TestClient(module.app); self.clients.append(c)
        r = c.post('/api/auth/login', json={'login': 'qa-' + name, 'password': password})
        self.assertEqual(r.status_code, 200, r.text)
        h = {'x-csrf-token': c.get('/api/me').json()['csrf']}
        if oid is not None: h['x-organization-id'] = str(oid)
        return c, h

    def post(self, c, h, path, body=None):
        return c.post(path, json=body if body is not None else {}, headers=h)

    def assembly(self, c, h, ids):
        return self.post(c, h, '/api/drafts/assemble',
                         {'title': 'Synthetic assembly', 'source_ids': ids, 'positions': ['bartender']})

    def counts(self):
        with SessionLocal() as db:
            return tuple(db.scalar(select(func.count()).select_from(m))
                         for m in (Course, ImportedAssessment, DraftOrigin))

    def issue(self, account='worker', c=None, h=None):
        r = self.post(c or self.manager, h or self.manager_h,
                      f'/api/staff/{self.accounts[account]}/recovery')
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()['url'].rsplit('/', 1)[1]

    def visitor(self):
        c = TestClient(module.app); self.clients.append(c); return c

    def accept(self, token, c=None):
        return (c or self.visitor()).post('/api/invites/' + token, json=INVITE_BODY)

    def live(self, token):
        return self.visitor().get('/api/invites/' + token).status_code

    def old_link(self, account='worker', expires=None):
        # Model legacy duplicates directly on the disposable database.
        import secrets
        token = secrets.token_urlsafe(32)
        with SessionLocal() as db:
            db.add(Invite(organization_id=self.oid, account_id=self.accounts[account],
                          token_hash=digest(token), kind='recovery',
                          expires_at=expires or now()+timedelta(hours=1)))
            db.commit()
        return token

    def test_source_denial_blocks_assembly_and_every_user_selected_consumer(self):
        source = self.sources[self.oid]
        before = self.counts()
        # Exercise the original BAROS-001 scenario with no mock of the assembly.
        direct=self.assembly(self.limited,self.limited_h,[source])
        self.assertEqual(direct.status_code,403,direct.text)
        self.assertEqual(self.counts(),before)
        for path in ['/api/sources', f'/api/sources/{source}', f'/api/sources/{source}/download']:
            r = self.limited.get(path); self.assertEqual(r.status_code, 403); self.assertNotIn(SOURCE_TEXT, r.text)
        calls = [
            ('/api/drafts/assemble', {'source_ids': [source], 'title': 'Denied source'}),
            ('/api/drafts/materials', {'source_ids': [source]}),
            ('/api/assessments', {'title': 'Denied assessment', 'source_ids': [source]}),
            ('/api/packages/import', {'package': PACKAGE, 'source_ids': [source]}),
            ('/api/jobs', {'source_ids': [source]}),
        ]
        with patch.dict(os.environ, {'BAROS_AI_ENABLED': '1'}), patch('baros.v2.ai.provider') as provider, patch('baros.v2.autobuild.assemble') as assemble:
            for path, body in calls:
                with self.subTest(path=path):
                    result = self.post(self.limited, self.limited_h, path, body)
                    self.assertEqual(result.status_code, 403, result.text)
                    self.assertNotIn(SOURCE_TEXT, result.text)
            assemble.assert_not_called(); provider.assert_not_called()
        self.assertEqual(self.counts(), before)

    def test_source_allowed_and_foreign_mixed_sources_denied(self):
        mine, foreign = self.sources[self.oid], self.sources[self.other]
        before = self.counts()
        self.assertEqual(self.assembly(self.manager, self.manager_h, [foreign]).status_code, 404)
        self.assertEqual(self.assembly(self.manager, self.manager_h, [mine, foreign]).status_code, 404)
        self.assertEqual(self.counts(), before)
        source = self.manager.get(f'/api/sources/{mine}').json()
        self.assertEqual(source['text'], SOURCE_TEXT)
        r = self.assembly(self.manager, self.manager_h, [mine])
        self.assertEqual(r.status_code, 200, r.text); self.assertFalse(r.json()['published'])
        course = self.manager.get(f"/api/courses/{r.json()['course_id']}").json()
        self.assertIn(SOURCE_TEXT, course['lessons'][0]['body'])
        self.assertEqual(course['source_ids'], [mine])
        owner, header = self.login('owner', oid=self.oid)
        self.assertEqual(self.assembly(owner, header, [mine]).status_code, 200)
        worker, h = self.login('worker')
        self.assertEqual(self.assembly(worker, h, [mine]).status_code, 403)

    def test_venue_restriction_and_extra_membership_sensitive_permission(self):
        with SessionLocal() as db:
            db.get(VenueSettings, self.oid).permissions_json = dump({'uploads_manage': False})
            db.commit()
        self.assertEqual(self.assembly(self.manager, self.manager_h, [self.sources[self.oid]]).status_code, 403)
        h = {**self.manager_h, 'x-organization-id': str(self.other)}
        self.assertEqual(self.assembly(self.manager, h, [self.sources[self.other]]).status_code, 403)
        with SessionLocal() as db:
            membership=db.get(VenueMembership, (self.accounts['manager'], self.other))
            membership.permissions_json = dump({'uploads_manage': True}); db.commit()
        self.assertEqual(self.assembly(self.manager, h, [self.sources[self.other]]).status_code, 200)

    def test_manual_learning_and_provenance_privacy_preserved(self):
        mine = self.sources[self.oid]
        r = self.post(self.limited, self.limited_h, '/api/courses', COURSE)
        self.assertEqual(r.status_code, 200, r.text); manual = r.json()['id']
        self.assertEqual(self.limited.get(f'/api/courses/{manual}').status_code, 200)
        r = self.post(self.limited, self.limited_h, '/api/assessments', {'title': 'Manual assessment'})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.post(self.limited, self.limited_h, '/api/packages/import', {'package': PACKAGE}).status_code, 200)
        r = self.assembly(self.manager, self.manager_h, [mine])
        self.assertEqual(r.status_code, 200, r.text); cid = r.json()['course_id']
        origin = next(x for x in self.manager.get('/api/drafts').json()['items'] if x['kind']=='course' and x['id']==cid)
        self.assertEqual(origin['sources'][0]['name'], SOURCE_NAME)
        r = self.limited.put('/api/drafts/sources', headers=self.limited_h,
                             json={'kind': 'course', 'resource_id': cid,
                                   'source_ids': [mine], 'origin_version': origin['origin_version']})
        self.assertEqual(r.status_code, 403)
        with SessionLocal() as db:
            db.add(Job(id='synthetic-source-job', organization_id=self.oid, account_id=self.accounts['manager'],
                       status='failed', context=SOURCE_TEXT, positions_json='["bartender"]',
                       source_ids_json=dump([mine]), phase=SOURCE_NAME, error=SOURCE_TEXT,
                       checkpoint=dump({'limitations': [SOURCE_TEXT]})))
            db.commit()
        r = self.limited.get('/api/drafts')
        self.assertEqual(r.status_code, 200); self.assertNotIn(SOURCE_NAME, r.text)
        item = next(x for x in r.json()['items'] if x['kind']=='course' and x['id']==cid)
        self.assertEqual(item['sources'], []); self.assertEqual(item['origin_version'], '')
        self.assertEqual(self.limited.get(f'/api/courses/{cid}').json()['source_ids'], [])
        jobs = self.limited.get('/api/jobs')
        self.assertEqual(jobs.status_code, 200); self.assertNotIn(SOURCE_NAME, jobs.text); self.assertNotIn(SOURCE_TEXT, jobs.text)
        full = self.manager.get('/api/jobs')
        self.assertIn(SOURCE_NAME, full.text)
        with patch.dict(os.environ, {'BAROS_AI_ENABLED': '1'}), patch('baros.v2.ai.provider') as provider:
            self.assertEqual(self.post(self.limited, self.limited_h, '/api/jobs/synthetic-source-job/retry').status_code, 403)
            provider.assert_not_called()
        # Existing learning content and its provenance are NOT deleted by the ACL change.
        self.assertEqual(self.manager.get(f'/api/courses/{cid}').json()['source_ids'], [mine])

    def test_worker_rejects_mismatched_tenant_without_external_call(self):
        with SessionLocal() as db:
            job = Job(id='synthetic-foreign-vision', organization_id=self.oid, account_id=self.accounts['manager'],
                      context='Synthetic context', positions_json='["bartender"]', status='running', lease_token='fixture-lease')
            db.add(job); db.commit()
        with patch('baros.v2.ai_vision.ai_providers.complete') as complete:
            with self.assertRaises(ValueError):
                asyncio.run(ai_vision.augment('synthetic-foreign-vision', 'fixture-lease',
                    {'vision_ids': [self.sources[self.other]]}, 'Synthetic context', lambda *args: None))
            complete.assert_not_called()
        other, h = self.login('foreign')
        cid = self.post(other, h, '/api/courses', COURSE).json()['id']
        with SessionLocal() as db:
            j = db.get(Job, 'synthetic-foreign-vision'); j.course_id = cid
            db.get(CourseSettings, cid).edit_version = 1
            db.flush()
            with self.assertRaises(ValueError):
                ai.persist_course(db, j, {'title': 'Denied', 'lessons': COURSE['lessons']})
            db.rollback()
        self.assertEqual(other.get(f'/api/courses/{cid}').json()['title'], COURSE['title'])

    def test_reissue_consumption_session_and_account_isolation(self):
        worker, worker_h = self.login('worker')
        older = self.issue(); unrelated = self.issue('peer'); latest = self.issue()
        self.assertEqual(self.live(older), 404)
        self.assertEqual(self.accept(older).status_code, 410)
        self.assertEqual(self.live(latest), 200)
        winner = self.visitor()
        result = self.accept(latest, winner); self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(self.live(latest), 404)
        self.assertEqual(self.accept(latest).status_code, 410)
        self.assertEqual(self.accept(older).status_code, 410)
        self.assertEqual(self.live(unrelated), 200)
        self.assertEqual(worker.get('/api/me').status_code, 401)
        self.assertEqual(winner.get('/api/me').json()['account']['id'], self.accounts['worker'])
        with SessionLocal() as db:
            account=db.get(Account,self.accounts['worker'])
            self.assertTrue(verify_password(result.json()['recovery_key'],account.password_hash))
            self.assertFalse(verify_password(PASSWORD,account.password_hash))
            self.assertEqual(account.organization_id,self.oid)
            self.assertEqual(db.scalar(select(func.count(LoginSession.token_hash)).where(LoginSession.account_id==account.id)),1)
            events = db.scalars(select(Event)).all()
            self.assertFalse(any(older in e.details or latest in e.details or result.json()['recovery_key'] in e.details for e in events))

    def test_legacy_duplicate_with_expired_or_consumed_latest_never_reopens_older(self):
        older = self.old_link()
        latest = self.old_link(expires=now()-timedelta(seconds=1))
        self.assertEqual(self.live(older),404)
        self.assertEqual(self.accept(older).status_code,410)
        self.assertEqual(self.accept(latest).status_code,410)
        next_latest = self.old_link()
        self.assertEqual(self.accept(next_latest).status_code,200)
        self.assertEqual(self.accept(older).status_code,410)
        with SessionLocal() as db:
            self.assertEqual(db.scalar(select(func.count(Invite.id)).where(Invite.account_id==self.accounts['worker'], Invite.used_at.is_(None))),0)

    def test_password_change_retires_links_but_failed_or_name_only_update_does_not(self):
        worker, h = self.login('worker')
        previous, _ = self.login('worker')
        link = self.issue()
        def profile(old='',new=''):
            return worker.put('/api/profile', headers=h,
                json={'name':'Synthetic changed','current_password':old,'new_password':new})
        self.assertEqual(profile('wrong',NEW_PASSWORD).status_code,400)
        self.assertEqual(self.live(link),200)
        self.assertEqual(profile().status_code,200)
        self.assertEqual(self.live(link),200)
        self.assertEqual(profile(PASSWORD,NEW_PASSWORD).status_code,200)
        self.assertEqual(self.accept(link).status_code,410)
        self.assertEqual(self.live(link),404)
        self.assertEqual(worker.get('/api/me').status_code,200)
        self.assertEqual(previous.get('/api/me').status_code,401)
        self.login('worker',NEW_PASSWORD)

    def test_disabled_account_links_do_not_revive_and_manager_scope_remains(self):
        token = self.issue()
        body={'name':'Synthetic worker','positions':['bartender'],'active':False}
        r = self.manager.put(f"/api/staff/{self.accounts['worker']}",json=body,headers=self.manager_h)
        self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(self.live(token),404)
        self.assertEqual(self.accept(token).status_code,410)
        r = self.post(self.manager,self.manager_h,f"/api/staff/{self.accounts['worker']}/recovery")
        self.assertEqual(r.status_code,403)
        r = self.manager.put(f"/api/staff/{self.accounts['worker']}",json={**body,'active':True},headers=self.manager_h)
        self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(self.accept(token).status_code,410)
        self.assertEqual(self.post(self.manager,self.manager_h,f"/api/staff/{self.accounts['limited']}/recovery").status_code,403)
        self.assertEqual(self.post(self.manager,self.manager_h,f"/api/staff/{self.accounts['foreign']}/recovery").status_code,404)
        owner,h=self.login('owner',oid=self.oid)
        manager_token=self.issue('limited',owner,h)
        self.assertEqual(self.accept(manager_token).status_code,200)

    def test_ordinary_invitation_is_not_a_recovery_link(self):
        import secrets
        invite=secrets.token_urlsafe(32)
        with SessionLocal() as db:
            db.add(Invite(organization_id=self.oid, token_hash=digest(invite), kind='manager',
                          expires_at=now()+timedelta(hours=1)));db.commit()
        self.issue();self.issue()
        self.assertEqual(self.live(invite),200)
        self.assertEqual(self.accept(invite).status_code,200)
        self.assertEqual(self.accept(invite).status_code,410)

    def race(self, f, g):
        gate=threading.Barrier(2)
        def call(fn):
            gate.wait(timeout=10); return fn()
        with ThreadPoolExecutor(max_workers=2) as pool:
            a,b=pool.submit(call,f),pool.submit(call,g)
            return a.result(timeout=25),b.result(timeout=25)

    def test_parallel_issuance_has_exactly_one_current_link(self):
        c2,h2=self.login('manager')
        t1,t2=self.race(lambda:self.issue(),lambda:self.issue(c=c2,h=h2))
        self.assertNotEqual(t1,t2)
        self.assertCountEqual([self.live(t1),self.live(t2)],[200,404])
        with SessionLocal() as db:
            self.assertEqual(db.scalar(select(func.count(Invite.id)).where(Invite.account_id==self.accounts['worker'],Invite.used_at.is_(None))),1)

    def test_parallel_consumption_legacy_duplicates_and_single_replay(self):
        old,new=self.old_link(),self.old_link()
        c1,c2=self.visitor(),self.visitor()
        first,second=self.race(lambda:self.accept(old,c1),lambda:self.accept(new,c2))
        self.assertEqual((first.status_code,second.status_code),(410,200))
        newest=self.issue()
        c3,c4=self.visitor(),self.visitor()
        a,b=self.race(lambda:self.accept(newest,c3),lambda:self.accept(newest,c4))
        self.assertCountEqual([a.status_code,b.status_code],[200,410])
        winner=a if a.status_code==200 else b
        with SessionLocal() as db:
            self.assertTrue(verify_password(winner.json()['recovery_key'],db.get(Account,self.accounts['worker']).password_hash))
            self.assertEqual(db.scalar(select(func.count(LoginSession.token_hash)).where(LoginSession.account_id==self.accounts['worker'])),1)
        self.assertEqual(c2.get('/api/me').status_code,401)

    def test_parallel_issue_and_consume_cannot_leave_old_link_active(self):
        older=self.issue()
        c1=self.visitor()
        new,r=self.race(lambda:self.issue(),lambda:self.accept(older,c1))
        self.assertIn(r.status_code,(200,410))
        self.assertEqual(self.live(older),404)
        self.assertEqual(self.live(new),200)
        self.assertEqual(self.accept(new).status_code,200)
        self.assertEqual(c1.get('/api/me').status_code,401)

    def test_password_login_in_flight_is_serialized_with_recovery(self):
        token=self.issue()
        c1,c2=self.visitor(),self.visitor()
        entered,release,recovery_waiting=threading.Event(),threading.Event(),threading.Event()
        original=module.verify_password
        original_lock=module.lock_account
        original_rate=module.rate
        def pause(password, hashed):
            entered.set()
            if not release.wait(10): raise RuntimeError('Test barrier timeout')
            return original(password,hashed)
        def observe_lock(db, **kwargs):
            if kwargs.get('account_id')==self.accounts['worker']:recovery_waiting.set()
            return original_lock(db,**kwargs)
        def observe_rate(db,key,*args,**kwargs):
            # SQLite serializes all writers, so the rate counter may wait
            # before reaching the per-account fallback. PostgreSQL waits on
            # the actual account row after completing rate().
            if engine.dialect.name=='sqlite' and key.startswith('invite:'):
                recovery_waiting.set()
            return original_rate(db,key,*args,**kwargs)
        with patch.object(module,'verify_password',side_effect=pause), patch.object(module,'lock_account',side_effect=observe_lock), patch.object(module,'rate',side_effect=observe_rate), ThreadPoolExecutor(max_workers=2) as pool:
            login=pool.submit(c1.post,'/api/auth/login',json={'login':'qa-worker','password':PASSWORD})
            try:
                self.assertTrue(entered.wait(10),'Login did not reach locked password verification')
                reset=pool.submit(self.accept,token,c2)
                self.assertTrue(recovery_waiting.wait(10),'Recovery did not reach the expected database write/lock')
                with self.assertRaises(TimeoutError):reset.result(timeout=.2)
            finally:
                release.set()
            self.assertEqual(login.result(timeout=25).status_code,200)
            self.assertEqual(reset.result(timeout=25).status_code,200)
        self.assertEqual(c1.get('/api/me').status_code,401)
        self.assertEqual(c2.get('/api/me').status_code,200)

    def test_failed_recovery_and_failed_issue_roll_back_atomically(self):
        worker,_=self.login('worker')
        token=self.issue()
        failing=TestClient(module.app,raise_server_exceptions=False)
        self.addCleanup(failing.close)
        with patch.object(module,'make_session',side_effect=RuntimeError('Synthetic rollback')):
            self.assertEqual(self.accept(token,failing).status_code,500)
        self.assertEqual(self.live(token),200)
        self.assertEqual(worker.get('/api/me').status_code,200)
        with SessionLocal() as db:
            self.assertTrue(verify_password(PASSWORD,db.get(Account,self.accounts['worker']).password_hash))
        # If creation aborts after revoking previous links, the prior link
        # remains valid because the revocation and insert share a transaction.
        failing.cookies.update(self.manager.cookies)
        with patch.object(module,'log',side_effect=RuntimeError('Synthetic rollback')):
            self.assertEqual(self.post(failing,self.manager_h,f"/api/staff/{self.accounts['worker']}/recovery").status_code,500)
        self.assertEqual(self.live(token),200)
        self.assertEqual(self.accept(token).status_code,200)
        self.assertEqual(worker.get('/api/me').status_code,401)

    def test_mismatched_recovery_account_organization_cannot_reset(self):
        import secrets
        token=secrets.token_urlsafe(32)
        with SessionLocal() as db:
            db.add(Invite(organization_id=self.other,account_id=self.accounts['worker'],
                          kind='recovery',token_hash=digest(token),expires_at=now()+timedelta(hours=1)))
            db.commit()
        self.assertEqual(self.live(token),404)
        self.assertEqual(self.accept(token).status_code,403)
        self.login('worker')


if __name__ == '__main__':
    unittest.main()
