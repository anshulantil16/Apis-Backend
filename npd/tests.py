from datetime import date

from django.core import mail
from django.test import TestCase, override_settings

from accounts.models import AppKey, PortalSession, PortalUser

from .models import LAST_PHASE, PACK_LEVEL_STAGE, PROOF_STAGE, PROOF_STATUSES, STAGE_STATUSES, NpdManager, NpdProduct, NpdUpdate


def st(stage):
    """A valid dropdown option for that stage."""
    return STAGE_STATUSES[stage][0]

BASE = '/api/npd'


class NpdTracker(TestCase):
    def setUp(self):
        NpdProduct.objects.all().delete()          # the seed migration's rows
        self.admin = PortalUser.objects.create(email='a@apisindia.com', employee_code='A1',
                                               name='Admin', is_superadmin=True)
        self.owner = PortalUser.objects.create(email='o@apisindia.com', employee_code='E1',
                                               name='Owner', app_access=[AppKey.NPD_TRACKER])
        self.viewer = PortalUser.objects.create(email='v@apisindia.com', employee_code='E2',
                                                name='Viewer', app_access=[AppKey.NPD_TRACKER])
        self.outsider = PortalUser.objects.create(email='x@apisindia.com', employee_code='E3',
                                                  name='Outsider')
        self.p = NpdProduct.objects.create(sr=1, start_date=date(2026, 1, 1), product='Honey 250g',
                                           owner=self.owner)

    def _auth(self, user):
        return {'HTTP_AUTHORIZATION': f'Bearer {PortalSession.start(user)}'}

    def _update(self, user, **body):
        return self.client.post(f'{BASE}/products/{self.p.id}/updates/', body,
                                content_type='application/json', **self._auth(user))

    def test_needs_the_grant_to_see_anything(self):
        self.assertEqual(self.client.get(f'{BASE}/products/').status_code, 401)
        self.assertEqual(self.client.get(f'{BASE}/products/', **self._auth(self.outsider)).status_code, 403)
        r = self.client.get(f'{BASE}/products/', **self._auth(self.viewer)).json()
        self.assertFalse(r['canManage'])
        self.assertEqual(r['products'], [])      # granted the tool, given no rights: sees nothing
        self.assertTrue(self.client.get(f'{BASE}/products/', **self._auth(self.owner)).json()
                        ['products'][0]['canUpdate'])

    def test_only_the_designated_employee_or_a_superadmin_updates(self):
        self.assertEqual(self._update(self.viewer, note='hi').status_code, 403)
        self.assertEqual(self._update(self.outsider, note='hi').status_code, 403)
        self.assertEqual(self._update(self.owner, note='Samples sent').status_code, 200)
        self.assertEqual(self._update(self.admin, note='Checked').status_code, 200)
        self.assertEqual(NpdUpdate.objects.filter(product=self.p).count(), 2)

    def test_a_pending_note_stays_and_completing_moves_on_until_done(self):
        r = self._update(self.owner, note='Still waiting', complete=False).json()
        self.assertEqual(r['phase'], 0)
        r = self._update(self.owner, note='Idea approved', complete=True).json()
        self.assertEqual(r['phase'], 1)
        self.assertEqual(r['updates'][-1]['phase'], 0)
        self.assertTrue(r['updates'][-1]['completedStage'])
        self.assertEqual(r['updates'][-1]['by'], 'Owner')
        self.p.refresh_from_db()
        self.p.completed = list(range(LAST_PHASE))
        self.p.phase = LAST_PHASE
        self.p.save()
        r = self._update(self.owner, note='Launched', complete=True).json()
        self.assertTrue(r['done'])
        self.assertEqual(r['phase'], LAST_PHASE)
        self.assertEqual(self._update(self.owner, note='again').status_code, 400)

    def test_a_stale_form_is_refused_and_the_actor_is_never_taken_from_the_body(self):
        self.assertEqual(self._update(self.owner, note='x', complete=True, phase=3).status_code, 409)
        self.assertEqual(self.p.updates.count(), 0)
        r = self._update(self.owner, note='ok', phase=0, by='Admin', by_id=self.admin.id).json()
        self.assertEqual(r['updates'][-1]['by'], 'Owner')

    def test_an_empty_note_is_refused(self):
        self.assertEqual(self._update(self.owner, note='   ').status_code, 400)

    def test_only_a_superadmin_designates_and_only_someone_with_the_grant(self):
        url = f'{BASE}/products/{self.p.id}/'
        self.assertEqual(self.client.patch(url, {'ownerId': self.viewer.id}, content_type='application/json',
                                           **self._auth(self.owner)).status_code, 403)
        r = self.client.patch(url, {'ownerId': self.outsider.id}, content_type='application/json',
                              **self._auth(self.admin))
        self.assertEqual(r.status_code, 400)
        self.assertIn('Admin Console', r.json()['error'])
        r = self.client.patch(url, {'ownerId': self.viewer.id}, content_type='application/json',
                              **self._auth(self.admin))
        self.assertEqual(r.status_code, 200)
        # The old owner loses the pen, the new one gains it.
        self.assertEqual(self._update(self.owner, note='x').status_code, 403)
        self.assertEqual(self._update(self.viewer, note='x').status_code, 200)

    def test_people_search_and_adding_products_are_superadmin_only(self):
        self.assertEqual(self.client.get(f'{BASE}/people/?search=Ow', **self._auth(self.owner)).status_code, 403)
        found = self.client.get(f'{BASE}/people/?search=Ow', **self._auth(self.admin)).json()
        self.assertEqual([p['name'] for p in found], ['Owner'])
        self.assertNotIn('email', found[0])
        body = {'product': 'Dates 1kg', 'ownerId': self.owner.id, 'details': 'Smaller pack',
                'productType': 'new', 'brand': 'Misk', 'category': 'Dates', 'version': 'V2'}
        # details, product type, brand, category and who gets access are required,
        # and the dropdowns accept only their listed values
        for k, bad in (('details', ''), ('productType', ''), ('productType', 'maybe'),
                       ('brand', ''), ('brand', 'Nestle'), ('category', ''), ('category', 'Soap'),
                       ('ownerId', None)):
            r = self.client.post(f'{BASE}/products/', {**body, k: bad},
                                 content_type='application/json', **self._auth(self.admin))
            self.assertEqual(r.status_code, 400, (k, bad))
        # only someone with the NPD grant can be given access
        r = self.client.post(f'{BASE}/products/', {**body, 'ownerId': self.outsider.id},
                             content_type='application/json', **self._auth(self.admin))
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.client.post(f'{BASE}/products/', body, content_type='application/json',
                                          **self._auth(self.owner)).status_code, 403)
        r = self.client.post(f'{BASE}/products/', body, content_type='application/json', **self._auth(self.admin))
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()['sr'], 2)
        self.assertEqual(r.json()['phase'], 0)
        self.assertEqual(r.json()['productType'], 'new')
        self.assertEqual((r.json()['brand'], r.json()['category'], r.json()['version']),
                         ('Misk', 'Dates', 'V2'))
        self.assertEqual(r.json()['owner']['id'], self.owner.id)
        lists = self.client.get(f'{BASE}/products/', **self._auth(self.admin)).json()
        self.assertIn('Nutrasip', lists['brands'])
        self.assertIn('Ginger Garlic Paste', lists['categories'])


class NpdHod(NpdTracker):
    """The HOD runs the tracker without being a super admin."""

    BODY = {'product': 'Jam 1kg', 'details': 'New pack', 'productType': 'new',
            'brand': 'Apis', 'category': 'Jam'}

    def _add(self, user):
        return self.client.post(f'{BASE}/products/', {**self.BODY, 'ownerId': self.viewer.id},
                                content_type='application/json', **self._auth(user))

    def _name_hod(self, actor, person):
        return self.client.post(f'{BASE}/managers/', {'userId': person.id},
                                content_type='application/json', **self._auth(actor))

    def test_only_a_superadmin_names_the_hod_and_the_hod_then_adds_and_assigns(self):
        hod = PortalUser.objects.create(email='h@apisindia.com', employee_code='H1', name='Hod',
                                        app_access=[AppKey.NPD_TRACKER])
        self.assertEqual(self._add(hod).status_code, 403)
        self.assertEqual(self._name_hod(hod, hod).status_code, 403)        # cannot name himself
        self.assertEqual(self._name_hod(self.admin, self.outsider).status_code, 400)  # no grant
        r = self._name_hod(self.admin, hod)
        self.assertEqual([m['name'] for m in r.json()], ['Hod'])

        lists = self.client.get(f'{BASE}/products/', **self._auth(hod)).json()
        self.assertTrue(lists['canManage'])
        self.assertFalse(lists['canSetManagers'])
        self.assertEqual(self.client.get(f'{BASE}/people/?search=Vie', **self._auth(hod)).status_code, 200)
        r = self._add(hod)
        self.assertEqual(r.status_code, 201, r.content)
        new = r.json()
        self.assertEqual(new['owner']['id'], self.viewer.id)
        # the HOD can edit it too, though it is assigned to somebody else
        self.assertTrue(new['canUpdate'])
        self.assertEqual(len(new['editStages']), LAST_PHASE + 1)
        ok = self.client.post(f'{BASE}/products/{new["id"]}/briefs/', {'note': 'HOD note'},
                              content_type='application/json', **self._auth(hod))
        self.assertEqual(ok.status_code, 200, ok.content)
        r = self.client.patch(f'{BASE}/products/{new["id"]}/', {'ownerId': self.owner.id},
                              content_type='application/json', **self._auth(hod))
        self.assertEqual(r.json()['owner']['id'], self.owner.id)

        # removed as HOD: back to viewing only
        self.client.delete(f'{BASE}/managers/?userId={hod.id}', **self._auth(self.admin))
        self.assertEqual(self._add(hod).status_code, 403)

    def test_full_access_from_the_admin_console_works_like_the_hod(self):
        full = PortalUser.objects.create(email='f@apisindia.com', employee_code='F1', name='Full',
                                         app_access=[AppKey.NPD_FULL])
        # one tick opens the tracker itself too
        self.assertIn(AppKey.NPD_TRACKER.value, full.allowed_apps)
        lists = self.client.get(f'{BASE}/products/', **self._auth(full)).json()
        self.assertTrue(lists['canManage'])
        self.assertFalse(lists['canReset'])                 # Reset stays the HOD's own
        self.assertEqual([p['id'] for p in lists['products']], [self.p.id])   # sees what is not his
        self.assertEqual(self._update(full, note='checked').status_code, 200)
        r = self._add(full)
        self.assertEqual(r.status_code, 201, r.content)
        r = self.client.patch(f'{BASE}/products/{r.json()["id"]}/', {'ownerId': self.owner.id},
                              content_type='application/json', **self._auth(full))
        self.assertEqual(r.json()['owner']['id'], self.owner.id)

        full.app_access = []
        full.save()
        self.assertEqual(self.client.get(f'{BASE}/products/', **self._auth(full)).status_code, 403)


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend', EMAIL_DEV_ONLY=True)
class NpdHodMail(NpdTracker):
    """The HOD is mailed when the person given access updates; an HOD's own
    update mails nobody."""

    def setUp(self):
        super().setUp()
        self.hod = PortalUser.objects.create(email='h@apisindia.com', employee_code='H1', name='Hod',
                                             app_access=[AppKey.NPD_TRACKER])
        NpdManager.objects.create(user=self.hod)

    def test_the_designated_person_updating_mails_each_hod(self):
        r = self.client.post(f'{BASE}/products/{self.p.id}/stages/2/',
                             {'note': 'RM checked', 'status': STAGE_STATUSES[2][1]},
                             content_type='application/json', **self._auth(self.owner))
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(len(mail.outbox), 1)
        m = mail.outbox[0]
        self.assertEqual(m.to, ['h@apisindia.com'])
        self.assertIn('Honey 250g', m.subject)
        self.assertIn('Owner', m.subject)
        self.assertIn('RM checked', m.body)
        self.assertIn('Dear Hod', m.body)
        self._update(self.owner, note='Brief moved on')
        self.client.post(f'{BASE}/products/{self.p.id}/briefs/', {'note': 'A brief'},
                         content_type='application/json', **self._auth(self.owner))
        self.assertEqual(len(mail.outbox), 3)

    def test_someone_given_edit_rights_updating_mails_the_hod_too(self):
        from .models import NpdAccess
        NpdAccess.objects.create(product=self.p, user=self.viewer, level='edit', stages=[3])
        r = self.client.post(f'{BASE}/products/{self.p.id}/stages/3/', {'note': 'Recipe locked', 'progress': True},
                             content_type='application/json', **self._auth(self.viewer))
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual([m.to for m in mail.outbox], [['h@apisindia.com']])
        self.assertIn('Recipe locked', mail.outbox[0].body)

    def test_the_mail_is_html_with_the_stage_beside_the_note(self):
        self.client.post(f'{BASE}/products/{self.p.id}/stages/4/', {'note': 'Shelf <life> ok', 'progress': True},
                         content_type='application/json', **self._auth(self.owner))
        m = mail.outbox[0]
        html, kind = m.alternatives[0]
        self.assertEqual(kind, 'text/html')
        self.assertIn('Stage 5: CLT (Central Location Test)', html)
        self.assertIn('Shelf &lt;life&gt; ok', html)            # escaped
        self.assertIn('== Stage 5: CLT (Central Location Test) ==', m.body)       # plain-text copy too

    def test_mail_preview_only_where_debug_is_on(self):
        with override_settings(DEBUG=False):
            self.assertEqual(self.client.get(f'{BASE}/mail-preview/').status_code, 404)
        with override_settings(DEBUG=True):
            r = self.client.get(f'{BASE}/mail-preview/')
        self.assertEqual(r.status_code, 200)
        self.assertIn(b'NPD Master Tracker', r.content)

    def test_the_mail_comes_from_the_fun_club_account_only(self):
        self._update(self.owner, note='hi')
        self.assertEqual(mail.outbox[0].from_email, 'apisfunclub@gmail.com')

    def test_no_fun_club_password_no_mail_from_any_other_account(self):
        from unittest import mock
        with override_settings(EMAIL_DEV_ONLY=False, NPD_EMAIL_HOST_PASSWORD=''), \
                mock.patch('npd.notify.get_connection') as conn:
            self.assertEqual(self._update(self.owner, note='hi').status_code, 200)
        conn.assert_not_called()
        self.assertEqual(mail.outbox, [])

    def test_only_the_hod_resets_and_it_needs_the_word(self):
        from .models import NpdAccess
        NpdAccess.objects.create(product=self.p, user=self.viewer, level='view')
        self._update(self.owner, note='x')
        url = f'{BASE}/reset/'
        post = lambda u, w: self.client.post(url, {'confirm': w}, content_type='application/json', **self._auth(u))
        self.assertFalse(self.client.get(f'{BASE}/products/', **self._auth(self.admin)).json()['canReset'])
        self.assertTrue(self.client.get(f'{BASE}/products/', **self._auth(self.hod)).json()['canReset'])
        self.assertEqual(post(self.admin, 'RESET').status_code, 403)     # super admin is not the HOD
        self.assertEqual(post(self.owner, 'RESET').status_code, 403)
        self.assertEqual(post(self.hod, 'yes').status_code, 400)
        self.assertEqual(NpdProduct.objects.count(), 1)
        r = post(self.hod, 'reset')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['removed']['products'], 1)
        self.assertEqual((NpdProduct.objects.count(), NpdUpdate.objects.count(), NpdAccess.objects.count()), (0, 0, 0))
        self.assertTrue(NpdManager.objects.filter(user=self.hod).exists())    # the HOD stays

    def test_an_hod_updating_mails_nobody(self):
        self.p.owner = self.hod
        self.p.save()
        r = self._update(self.hod, note='My own note')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(mail.outbox, [])

    def test_no_hod_no_mail(self):
        NpdManager.objects.all().delete()
        self._update(self.owner, note='hi')
        self.assertEqual(mail.outbox, [])


class NpdStageDetailsAndBriefs(NpdTracker):
    """The Add form on a stage popup, and the Add form on View details."""

    def _post(self, user, path, **body):
        return self.client.post(f'{BASE}/products/{self.p.id}/{path}', body,
                                content_type='application/json', **self._auth(user))

    def test_the_update_form_writes_a_progress_entry_with_no_activity(self):
        from .models import PACK_LEVEL_STAGE
        for stage in (2, PACK_LEVEL_STAGE):     # packaging asks no level here
            r = self._post(self.owner, f'stages/{stage}/', note='details only', progress=True,
                           status='ignored', packLevel='Primary')
            self.assertEqual(r.status_code, 200, r.content)
            last = max(r.json()['updates'], key=lambda u: u['id'])
            self.assertEqual((last['kind'], last['phase'], last['status'], last['packLevel']),
                             ('progress', stage, '', ''))
        r = self._post(self.owner, 'stages/2/', note='and done', progress=True, complete=True).json()
        self.assertIn(2, r['completedStages'])
        # without "progress" an activity is still required
        self.assertEqual(self._post(self.owner, 'stages/2/', note='x').status_code, 400)

    def test_stage_details_need_a_listed_status_and_move_nothing(self):
        self.p.phase = 2
        self.p.save()
        self.assertEqual(self._post(self.owner, 'stages/1/', note='Done', status='Made up').status_code, 400)
        # an option from ANOTHER stage's list is refused too
        self.assertEqual(self._post(self.owner, 'stages/1/', note='Done', status=st(0)).status_code, 400)
        r = self._post(self.owner, 'stages/1/', note='Going in-house', status='In-house')
        self.assertEqual(r.status_code, 200)
        u = r.json()['updates'][-1]
        self.assertEqual((u['kind'], u['phase'], u['status'], u['by']), ('stage', 1, 'In-house', 'Owner'))
        self.assertEqual(r.json()['phase'], 2)                       # did not move

    def test_packaging_development_needs_a_packaging_level(self):
        path = f'stages/{PACK_LEVEL_STAGE}/'
        s = st(PACK_LEVEL_STAGE)
        self.assertEqual(self._post(self.owner, path, note='x', status=s).status_code, 400)
        self.assertEqual(self._post(self.owner, path, note='x', status=s, packLevel='Quaternary').status_code, 400)
        r = self._post(self.owner, path, note='Carton chosen', status=s, packLevel='Secondary')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['updates'][-1]['packLevel'], 'Secondary')
        # any other stage ignores it and stores nothing
        r = self._post(self.owner, 'stages/1/', note='x', status='In-house', packLevel='Primary')
        self.assertEqual(r.json()['updates'][-1]['packLevel'], '')

    def test_a_rejected_proof_counts_days_until_it_is_accepted(self):
        from datetime import timedelta
        from unittest import mock
        from django.utils import timezone
        path, chroma = f'stages/{PROOF_STAGE}/', PROOF_STATUSES[1]
        self.assertEqual(self._post(self.owner, path, note='x', status=chroma).status_code, 400)
        self.assertEqual(self._post(self.owner, path, note='x', status=chroma, decision='maybe').status_code, 400)
        day0 = timezone.localdate()
        r = self._post(self.owner, path, note='colour off', status=chroma, decision='reject').json()
        pr = {x['status']: x for x in r['proofs']}
        self.assertEqual((pr[chroma]['state'], pr[chroma]['days']), ('rejected', 0))
        self.assertEqual(pr[PROOF_STATUSES[0]]['state'], 'pending')
        with mock.patch('django.utils.timezone.localdate', return_value=day0 + timedelta(days=3)):
            r = self.client.get(f'{BASE}/products/', **self._auth(self.owner)).json()
            pr = {x['status']: x for x in next(q for q in r['products'] if q['id'] == self.p.id)['proofs']}
            self.assertEqual((pr[chroma]['state'], pr[chroma]['days']), ('rejected', 3))
            # rejected again: the count still runs from the FIRST rejection
            self._post(self.owner, path, note='still off', status=chroma, decision='reject')
            r = self._post(self.owner, path, note='good now', status=chroma, decision='accept').json()
        pr = {x['status']: x for x in r['proofs']}[chroma]
        self.assertEqual((pr['state'], pr['days'], pr['rejections']), ('accepted', 3, 2))
        self.assertEqual(r['updates'][-1]['decision'], 'accept')
        # an activity that is not a proof stores no decision
        other = next(x for x in STAGE_STATUSES[PROOF_STAGE] if x not in PROOF_STATUSES)
        r = self._post(self.owner, path, note='x', status=other, decision='reject').json()
        self.assertEqual(max(r['updates'], key=lambda u: u['id'])['decision'], '')

    def test_only_a_done_product_is_removed_and_only_by_a_super_admin(self):
        self.assertEqual(self._post(self.admin, 'remove/', removed=True).status_code, 400)   # not done
        self.p.done = True
        self.p.save()
        self.assertEqual(self._post(self.owner, 'remove/', removed=True).status_code, 403)
        self.assertEqual(self._post(self.admin, 'remove/', removed='yes').status_code, 400)
        r = self._post(self.admin, 'remove/', removed=True).json()
        self.assertTrue(r['removed'])
        self.assertEqual(r['removedBy'], self.admin.name)
        # removed products take no more writing
        self.assertEqual(self._post(self.owner, 'briefs/', note='x').status_code, 400)
        self.assertEqual(self._post(self.owner, 'stages/1/', note='x', status='In-house').status_code, 400)
        # still listed (the Done tab reads it), and can be put back
        rows = self.client.get(f'{BASE}/products/', **self._auth(self.owner)).json()['products']
        self.assertTrue(next(x for x in rows if x['id'] == self.p.id)['removed'])
        r = self._post(self.admin, 'remove/', removed=False).json()
        self.assertEqual((r['removed'], r['removedBy']), (False, ''))

    def _rights(self, user, who, **body):
        return self.client.post(f'{BASE}/products/{self.p.id}/access/', {'userId': who.id, **body},
                                content_type='application/json', **self._auth(user))

    def _list(self, user):
        return self.client.get(f'{BASE}/products/', **self._auth(user)).json()['products']

    def test_hod_gives_view_and_edit_rights_on_one_product(self):
        self.assertEqual(self._rights(self.owner, self.viewer, level='view').status_code, 403)
        self.assertEqual(self._rights(self.admin, self.viewer, level='admin').status_code, 400)
        # view: sees it, writes nothing; the access list is shown to managers only
        r = self._rights(self.admin, self.viewer, level='view').json()
        self.assertEqual([(a['id'], a['level']) for a in r['access']], [(self.viewer.id, 'view')])
        rows = self._list(self.viewer)
        self.assertEqual([x['id'] for x in rows], [self.p.id])
        self.assertEqual((rows[0]['editStages'], rows[0]['canUpdate']), ([], False))
        self.assertNotIn('access', rows[0])
        self.assertEqual(self._post(self.viewer, 'stages/2/', note='x', progress=True).status_code, 403)
        # edit, stages 2 and 5 only: writes there, not elsewhere, and no brief details
        self._rights(self.admin, self.viewer, level='edit', stages=[5, 2, 2])
        row = self._list(self.viewer)[0]
        self.assertEqual((row['editStages'], row['canUpdate']), ([2, 5], False))
        self.assertEqual(self._post(self.viewer, 'stages/2/', note='x', progress=True).status_code, 200)
        self.assertEqual(self._post(self.viewer, 'stages/3/', note='x', progress=True).status_code, 403)
        self.assertEqual(self._post(self.viewer, 'briefs/', note='x').status_code, 403)
        # edit, whole product
        self._rights(self.admin, self.viewer, level='edit', stages=[])
        self.assertTrue(self._list(self.viewer)[0]['canUpdate'])
        self.assertEqual(self._post(self.viewer, 'briefs/', note='x').status_code, 200)
        # taken away: gone from their list
        r = self.client.delete(f'{BASE}/products/{self.p.id}/access/?userId={self.viewer.id}', **self._auth(self.admin))
        self.assertEqual(r.json()['access'], [])
        self.assertEqual(self._list(self.viewer), [])

    def test_rights_picker_lists_every_employee_from_the_punch_api(self):
        from unittest import mock
        from django.core.cache import cache
        cache.delete('npd:roster')
        api = [{'EmployeeCode': 'E3', 'EmployeeName': 'Outsider', 'Designation': 'Chemist'},
               {'EmployeeCode': 'P99', 'EmployeeName': 'Plant Worker', 'Designation': '-'},
               {'EmployeeCode': 'E3', 'EmployeeName': 'Outsider', 'Designation': 'Chemist'}]   # one row per person
        reply = mock.Mock(status_code=200, json=lambda: api)
        with mock.patch('npd.employees.punch_today._source', return_value=('https://punch.example', 'k')), \
                mock.patch('npd.employees.requests.get', return_value=reply) as get:
            url = f'{BASE}/employees/?search=o'
            self.assertEqual(self.client.get(url, **self._auth(self.owner)).status_code, 403)
            self.assertEqual(self.client.get(f'{BASE}/employees/?search=x', **self._auth(self.admin)).json()['employees'], [])
            r = self.client.get(f'{BASE}/employees/?search=er', **self._auth(self.admin)).json()
            self.client.get(f'{BASE}/employees/?search=er', **self._auth(self.admin))   # cached
        self.assertEqual(get.call_count, 1)
        self.assertNotIn('Employeecode', get.call_args.kwargs['params'])          # whole roster, no code
        self.assertEqual(r['source'], 'api')
        rows = {e['code']: e for e in r['employees']}
        self.assertEqual(set(rows), {'E3', 'P99'})
        self.assertEqual((rows['E3']['id'], rows['E3']['canSignIn'], rows['E3']['hasAccess']),
                         (self.outsider.id, True, False))
        self.assertEqual((rows['P99']['id'], rows['P99']['designation']), (None, ''))
        cache.delete('npd:roster')
        # picked by code: no intranet account is refused; an account without the tool gets it
        body = {'level': 'view'}
        r = self.client.post(f'{BASE}/products/{self.p.id}/access/', {**body, 'employeeCode': 'P99'},
                             content_type='application/json', **self._auth(self.admin))
        self.assertEqual(r.status_code, 400)
        r = self.client.post(f'{BASE}/products/{self.p.id}/access/', {**body, 'employeeCode': 'e3'},
                             content_type='application/json', **self._auth(self.admin))
        self.assertEqual(r.status_code, 200, r.content)
        self.outsider.refresh_from_db()
        self.assertTrue(self.outsider.can_open(AppKey.NPD_TRACKER))
        self.assertEqual([x['id'] for x in self._list(self.outsider)], [self.p.id])

    def test_a_product_is_held_or_dropped_mid_way_and_resumed(self):
        self.assertEqual(self._post(self.owner, 'halt/', halt='hold').status_code, 403)
        self.assertEqual(self._post(self.admin, 'halt/', halt='paused').status_code, 400)
        r = self._post(self.admin, 'halt/', halt='hold', reason='waiting on vendor').json()
        self.assertEqual((r['halt'], r['haltedBy'], r['haltReason']), ('hold', self.admin.name, 'waiting on vendor'))
        # a stopped product takes no updates, by anybody
        self.assertEqual(self._post(self.owner, 'briefs/', note='x').status_code, 400)
        self.assertEqual(self._post(self.owner, 'stages/1/', note='x', status=st(1)).status_code, 400)
        self.assertEqual(self._post(self.owner, 'updates/', note='x').status_code, 400)
        r = self._post(self.admin, 'halt/', halt='dropped').json()
        self.assertEqual(r['halt'], 'dropped')
        r = self._post(self.admin, 'halt/', halt='').json()
        self.assertEqual((r['halt'], r['haltedBy'], r['haltReason'], r['haltedOn']), ('', '', '', None))
        self.assertEqual(self._post(self.owner, 'briefs/', note='back on').status_code, 200)
        # a finished product cannot be stopped
        self.p.done = True
        self.p.save()
        self.assertEqual(self._post(self.admin, 'halt/', halt='hold').status_code, 400)

    def test_any_stage_in_any_order(self):
        self.assertEqual(self._post(self.owner, 'stages/9/', note='x', status=st(9)).status_code, 200)
        self.assertEqual(self._post(self.owner, f'stages/{LAST_PHASE + 1}/', note='x', status='x').status_code, 404)

    def test_stages_complete_out_of_order_and_the_product_sits_at_the_first_open_one(self):
        r = self._post(self.owner, 'stages/0/', note='ok', status=st(0), complete=True).json()
        self.assertEqual((r['completedStages'], r['phase']), ([0], 1))
        r = self._post(self.owner, 'stages/4/', note='lab trial done early', status=st(4), complete=True).json()
        self.assertEqual((r['completedStages'], r['phase'], r['done']), ([0, 4], 1, False))
        self.assertTrue(r['updates'][-1]['completedStage'])
        for s in range(1, LAST_PHASE):
            if s != 4:
                r = self._post(self.owner, f'stages/{s}/', note='ok', status=st(s), complete=True,
                               packLevel='Primary' if s == PACK_LEVEL_STAGE else '').json()
        self.assertEqual((r['phase'], r['done']), (LAST_PHASE, False))
        r = self._update(self.owner, note='Launched', complete=True).json()       # the Update form, last stage
        self.assertTrue(r['done'])
        self.assertEqual(r['completedStages'], list(range(LAST_PHASE + 1)))

    def test_completing_from_update_needs_no_note_but_pending_does(self):
        self.assertEqual(self._update(self.owner, note='', complete=False).status_code, 400)
        r = self._update(self.owner, note='', complete=True).json()
        self.assertEqual((r['completedStages'], r['phase'], r['updates'][-1]['note']), ([0], 1, ''))

    def test_details_without_complete_move_nothing(self):
        r = self._post(self.owner, 'stages/2/', note='machine check pending', status=st(2)).json()
        self.assertEqual((r['completedStages'], r['phase']), ([], 0))

    def test_only_the_designated_employee_or_a_superadmin_adds(self):
        for path, body in (('stages/0/', {'note': 'x', 'status': st(0)}), ('briefs/', {'note': 'x'})):
            self.assertEqual(self._post(self.viewer, path, **body).status_code, 403)
            self.assertEqual(self._post(self.outsider, path, **body).status_code, 403)
            self.assertEqual(self._post(self.admin, path, **body).status_code, 200)
        self.assertEqual(self.p.updates.count(), 2)

    def test_brief_details_have_no_stage_and_the_list_carries_every_stages_options(self):
        u = self._post(self.owner, 'briefs/', note='Target: Diwali launch').json()['updates'][-1]
        self.assertEqual((u['kind'], u['phase'], u['note']), ('brief', None, 'Target: Diwali launch'))
        self.assertEqual(self._post(self.owner, 'briefs/', note='  ').status_code, 400)
        r = self.client.get(f'{BASE}/products/', **self._auth(self.viewer)).json()
        self.assertEqual(len(r['phases']), 11)
        self.assertEqual(len(r['stageStatuses']), 11)
        self.assertIn('Shelf-life study', r['stageStatuses'][5])


import shutil
import tempfile

from django.core.files.uploadedfile import SimpleUploadedFile

from .models import ATTACH_STAGES, PHASES, NpdAttachment

_MEDIA = tempfile.mkdtemp()


@override_settings(MEDIA_ROOT=_MEDIA)
class NpdAttachments(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(_MEDIA, ignore_errors=True)

    def setUp(self):
        NpdProduct.objects.all().delete()
        self.owner = PortalUser.objects.create(email='o@apisindia.com', employee_code='E1',
                                               name='Owner', app_access=[AppKey.NPD_TRACKER])
        self.other = PortalUser.objects.create(email='v@apisindia.com', employee_code='E2',
                                               name='Other', app_access=[AppKey.NPD_TRACKER])
        self.p = NpdProduct.objects.create(sr=1, start_date=date(2026, 1, 1), product='Honey', owner=self.owner)
        self.clt = PHASES.index('CLT (Central Location Test)')

    def _auth(self, user):
        return {'HTTP_AUTHORIZATION': f'Bearer {PortalSession.start(user)}'}

    def _up(self, user, stage, name, body):
        return self.client.post(f'{BASE}/products/{self.p.id}/stages/{stage}/files/',
                                {'file': SimpleUploadedFile(name, body)}, **self._auth(user))

    def test_attach_download_and_remove(self):
        self.assertEqual(len(ATTACH_STAGES), 6)
        r = self._up(self.owner, self.clt, 'report.pdf', b'%PDF-1.4 hello')
        self.assertEqual(r.status_code, 200, r.content)
        a = r.json()['attachments'][0]
        self.assertEqual((a['name'], a['phase'], a['canDelete']), ('report.pdf', self.clt, True))
        url = f'{BASE}/products/{self.p.id}/files/{a["id"]}/'
        got = self.client.get(url, **self._auth(self.owner))
        self.assertEqual(got.status_code, 200)
        self.assertEqual(b''.join(got.streaming_content), b'%PDF-1.4 hello')
        # Somebody who cannot see the product gets nothing, not even that it exists.
        self.assertEqual(self.client.get(url, **self._auth(self.other)).status_code, 404)
        self.assertEqual(self.client.get(f'/media/{NpdAttachment.objects.get().file.name}').status_code, 404)
        path = NpdAttachment.objects.get().file.path
        self.assertEqual(self.client.delete(url, **self._auth(self.owner)).status_code, 200)
        self.assertFalse(NpdAttachment.objects.exists())
        import os
        self.assertFalse(os.path.exists(path))

    def test_a_file_can_belong_to_an_update_at_that_stage(self):
        u = NpdUpdate.objects.create(product=self.p, kind='stage', phase=self.clt, note='x', on_date=date(2026, 1, 2))
        other = NpdUpdate.objects.create(product=self.p, kind='stage', phase=0, note='y', on_date=date(2026, 1, 2))
        url = f'{BASE}/products/{self.p.id}/stages/{self.clt}/files/'
        r = self.client.post(url, {'file': SimpleUploadedFile('a.pdf', b'%PDF-1'), 'updateId': u.id}, **self._auth(self.owner))
        self.assertEqual(r.json()['attachments'][0]['updateId'], u.id)
        r = self.client.post(url, {'file': SimpleUploadedFile('a.pdf', b'%PDF-1'), 'updateId': other.id}, **self._auth(self.owner))
        self.assertEqual(r.status_code, 400)

    def test_only_allowed_stages_types_and_real_files(self):
        self.assertEqual(self._up(self.owner, 0, 'a.pdf', b'%PDF-1').status_code, 404)     # Brief stage
        self.assertEqual(self._up(self.owner, self.clt, 'a.docx', b'PK\x03\x04').status_code, 400)
        self.assertEqual(self._up(self.owner, self.clt, 'a.png', b'<svg>').status_code, 400)
        self.assertEqual(self._up(self.other, self.clt, 'a.pdf', b'%PDF-1').status_code, 403)
        for name, body in (('a.jpg', b'\xff\xd8\xff\xe0x'), ('a.PNG', b'\x89PNG\r\n\x1a\nx'),
                           ('d.pptx', b'PK\x03\x04x')):
            self.assertEqual(self._up(self.owner, self.clt, name, body).status_code, 200, name)

    def test_a_held_product_takes_no_files_and_reset_removes_them(self):
        self._up(self.owner, self.clt, 'a.pdf', b'%PDF-1')
        path = NpdAttachment.objects.get().file.path
        self.p.halt = 'hold'
        self.p.save()
        self.assertEqual(self._up(self.owner, self.clt, 'b.pdf', b'%PDF-1').status_code, 400)
        NpdProduct.objects.all().delete()
        import os
        self.assertFalse(os.path.exists(path))


class SwapCltLabTestMigration(TestCase):
    def test_stage_4_and_5_rows_change_places(self):
        import importlib
        from django.apps import apps
        from .models import NpdAccess
        mig = importlib.import_module('npd.migrations.0016_swap_clt_lab_test')
        NpdProduct.objects.all().delete()
        u = PortalUser.objects.create(email='o@apisindia.com', employee_code='E1', name='O')
        p = NpdProduct.objects.create(sr=1, start_date=date(2026, 1, 1), product='X',
                                      completed=[0, 1, 2, 3, 4], phase=5)
        a = NpdUpdate.objects.create(product=p, phase=4, note='lab', on_date=date(2026, 1, 2))
        b = NpdUpdate.objects.create(product=p, phase=5, note='clt', on_date=date(2026, 1, 2))
        acc = NpdAccess.objects.create(product=p, user=u, level='edit', stages=[5, 7])
        mig.swap(apps, None)
        p.refresh_from_db(); a.refresh_from_db(); b.refresh_from_db(); acc.refresh_from_db()
        self.assertEqual((a.phase, b.phase), (5, 4))
        self.assertEqual((p.completed, p.phase), ([0, 1, 2, 3, 5], 4))
        self.assertEqual(acc.stages, [4, 7])
