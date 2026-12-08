"""Portal sign-in, with the development bypass under a microscope.

The bypass registers a caller and hands back the sign-in code, so if it were
ever live on a server it would be a complete authentication bypass: anyone
could name any @apisindia.com address and be let in as that person. It is
gated on PORTAL_DEV_LOGIN, which is deliberately NOT tied to DEBUG — DEBUG
defaults to True when unset in config/settings.py, so a server whose .env
forgot the line would silently enable it.

Most of what follows is therefore about proving the gate is shut by default.
"""
from django.test import TestCase, override_settings
from django.utils import timezone
from config.tz import IST
from unittest import mock
from datetime import date, timedelta

import io

from accounts.services import hrms
from django.core.management import call_command
from django.core.management.base import CommandError

from .models import HrmsSyncLog
from .views import serialize_user

from .models import PortalOTP, PortalSession, PortalUser, SUPERADMIN_BOOTSTRAP_EMAIL

REQUEST = '/api/accounts/portal/request-otp/'
VERIFY = '/api/accounts/portal/verify-otp/'
ME = '/api/accounts/portal/me/'

DEV_ON = override_settings(PORTAL_DEV_LOGIN=True)
DEV_OFF = override_settings(PORTAL_DEV_LOGIN=False)


def ask(client, email):
    return client.post(REQUEST, {'email': email}, content_type='application/json')


@DEV_OFF
class DevLoginDisabled(TestCase):
    """The deployed configuration. Nothing here may leak a code or a user."""

    def test_unknown_address_is_not_registered(self):
        ask(self.client, 'rainy@apisindia.com')
        self.assertFalse(PortalUser.objects.filter(email='rainy@apisindia.com').exists())

    def test_no_code_is_ever_returned(self):
        r = ask(self.client, 'rainy@apisindia.com')
        self.assertNotIn('dev_otp', r.json())

    def test_unknown_address_is_indistinguishable_from_a_known_one(self):
        """Otherwise the endpoint is a directory of who works here."""
        PortalUser.objects.create(email='real@apisindia.com', employee_code='E1', name='Real')
        with override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend'):
            known = ask(self.client, 'real@apisindia.com')
        unknown = ask(self.client, 'ghost@apisindia.com')
        self.assertEqual(known.status_code, unknown.status_code)
        self.assertEqual(set(known.json()), set(unknown.json()))

    def test_no_session_without_a_valid_code(self):
        r = self.client.post(VERIFY, {'email': 'rainy@apisindia.com', 'otp': '123456'},
                             content_type='application/json')
        self.assertEqual(r.status_code, 400)
        self.assertEqual(PortalSession.objects.count(), 0)


@DEV_ON
class DevLoginEnabled(TestCase):
    """A developer's machine: no HRMS directory, no SMTP credentials."""

    def test_company_address_is_registered_on_first_use(self):
        ask(self.client, 'rainy@apisindia.com')
        u = PortalUser.objects.get(email='rainy@apisindia.com')
        self.assertTrue(u.is_active)
        self.assertFalse(u.is_superadmin, 'a dev account must not be an administrator')

    def test_code_comes_back_in_the_response(self):
        r = ask(self.client, 'rainy@apisindia.com')
        self.assertRegex(r.json().get('dev_otp', ''), r'^\d{6}$')

    def test_the_returned_code_actually_signs_you_in(self):
        code = ask(self.client, 'rainy@apisindia.com').json()['dev_otp']
        r = self.client.post(VERIFY, {'email': 'rainy@apisindia.com', 'otp': code},
                             content_type='application/json')
        self.assertEqual(r.status_code, 200, r.content)
        token = r.json()['token']

        me = self.client.get(ME, HTTP_AUTHORIZATION=f'Bearer {token}')
        self.assertEqual(me.status_code, 200)
        self.assertEqual(me.json()['user']['email'], 'rainy@apisindia.com')

    def test_a_wrong_code_is_still_refused(self):
        """The bypass must shorten the setup, not weaken the check."""
        ask(self.client, 'rainy@apisindia.com')
        r = self.client.post(VERIFY, {'email': 'rainy@apisindia.com', 'otp': '000000'},
                             content_type='application/json')
        self.assertEqual(r.status_code, 400)
        self.assertEqual(PortalSession.objects.count(), 0)

    def test_outside_addresses_are_still_refused(self):
        ask(self.client, 'attacker@gmail.com')
        self.assertFalse(PortalUser.objects.filter(email='attacker@gmail.com').exists())

    def test_an_existing_person_is_not_overwritten(self):
        """Signing in must never reset someone's real access."""
        PortalUser.objects.create(email='hod@apisindia.com', employee_code='E9',
                                  name='Head of Dept', app_access=['tada'])
        ask(self.client, 'hod@apisindia.com')
        u = PortalUser.objects.get(email='hod@apisindia.com')
        self.assertEqual(u.employee_code, 'E9')
        self.assertEqual(u.app_access, ['tada'])

    def test_a_disabled_person_stays_disabled(self):
        """Otherwise the bypass silently re-admits someone who was switched off."""
        PortalUser.objects.create(email='gone@apisindia.com', employee_code='E8',
                                  name='Left', is_active=False)
        ask(self.client, 'gone@apisindia.com')
        self.assertFalse(PortalUser.objects.get(email='gone@apisindia.com').is_active)


class BootstrapSuperadmin(TestCase):
    """The founding account has to work on a completely empty database."""

    @DEV_OFF
    @override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
    def test_created_on_demand_without_the_dev_flag(self):
        ask(self.client, SUPERADMIN_BOOTSTRAP_EMAIL)
        u = PortalUser.objects.get(email=SUPERADMIN_BOOTSTRAP_EMAIL)
        self.assertTrue(u.is_superadmin)

    @DEV_ON
    def test_signs_in_end_to_end(self):
        code = ask(self.client, SUPERADMIN_BOOTSTRAP_EMAIL).json()['dev_otp']
        r = self.client.post(VERIFY, {'email': SUPERADMIN_BOOTSTRAP_EMAIL, 'otp': code},
                             content_type='application/json')
        self.assertTrue(r.json()['user']['is_superadmin'])


@DEV_ON
class CodeHandling(TestCase):
    """Properties that must hold however the code was delivered."""

    def setUp(self):
        self.email = 'dev@apisindia.com'

    def test_a_code_cannot_be_used_twice(self):
        code = ask(self.client, self.email).json()['dev_otp']
        body = {'email': self.email, 'otp': code}
        self.assertEqual(self.client.post(VERIFY, body, content_type='application/json')
                         .status_code, 200)
        self.assertEqual(self.client.post(VERIFY, body, content_type='application/json')
                         .status_code, 400)

    def test_codes_are_not_stored_in_the_clear(self):
        code = ask(self.client, self.email).json()['dev_otp']
        self.assertNotIn(code, [o.code_hash for o in PortalOTP.objects.all()])

    def test_attempts_are_capped(self):
        """The last allowed guess answers 429 and burns the code; the request
        after that finds nothing outstanding, which is a 400, not another 429."""
        code = ask(self.client, self.email).json()['dev_otp']
        for _ in range(PortalOTP.MAX_ATTEMPTS):
            r = self.client.post(VERIFY, {'email': self.email, 'otp': '000000'},
                                 content_type='application/json')
        self.assertEqual(r.status_code, 429)

        # And the real code is dead too — exhausting the guesses burns it.
        r = self.client.post(VERIFY, {'email': self.email, 'otp': code},
                             content_type='application/json')
        self.assertEqual(r.status_code, 400)
        self.assertEqual(PortalSession.objects.count(), 0)


@DEV_OFF
class SessionTokens(TestCase):
    def setUp(self):
        self.user = PortalUser.objects.create(email='s@apisindia.com', employee_code='E2',
                                              name='Session Tester')

    def test_me_rejects_a_missing_or_bogus_token(self):
        self.assertEqual(self.client.get(ME).status_code, 401)
        self.assertEqual(self.client.get(ME, HTTP_AUTHORIZATION='Bearer nonsense').status_code, 401)

    def test_tokens_are_not_stored_in_the_clear(self):
        raw = PortalSession.start(self.user)
        self.assertTrue(PortalSession.objects.exclude(token_hash=raw).exists())
        self.assertFalse(PortalSession.objects.filter(token_hash=raw).exists())

    def test_a_revoked_session_stops_working(self):
        raw = PortalSession.start(self.user)
        self.assertEqual(self.client.get(ME, HTTP_AUTHORIZATION=f'Bearer {raw}').status_code, 200)
        PortalSession.objects.update(revoked_at=__import__('django.utils.timezone',
                                                           fromlist=['timezone']).now())
        self.assertEqual(self.client.get(ME, HTTP_AUTHORIZATION=f'Bearer {raw}').status_code, 401)

    def test_deactivating_someone_kills_their_live_session(self):
        raw = PortalSession.start(self.user)
        PortalUser.objects.filter(pk=self.user.pk).update(is_active=False)
        self.assertEqual(self.client.get(ME, HTTP_AUTHORIZATION=f'Bearer {raw}').status_code, 401)


@DEV_OFF
class AdminConsolePowers(TestCase):
    """What an administrator can actually do to an account.

    The console could toggle switches but not edit an address, add a person, or
    remove one - so the endpoint that existed was unreachable and the ones that
    mattered were missing.
    """

    def setUp(self):
        self.admin = PortalUser.objects.create(
            email=SUPERADMIN_BOOTSTRAP_EMAIL, employee_code='APIS-ADMIN',
            name='Anshul Antil', is_superadmin=True)
        self.token = PortalSession.start(self.admin)
        self.other = PortalUser.objects.create(
            email='someone@apisindia.com', employee_code='E1', name='Some One',
            app_access=['home'])
        self.auth = {'HTTP_AUTHORIZATION': f'Bearer {self.token}'}

    def patch(self, user, body):
        return self.client.patch(f'/api/accounts/portal/admin/users/{user.id}/', body,
                                 content_type='application/json', **self.auth)

    def post(self, path, body):
        return self.client.post(f'/api/accounts/portal/admin/{path}', body,
                                content_type='application/json', **self.auth)

    def remove(self, user, name, auth=None):
        return self.client.delete(f'/api/accounts/portal/admin/users/{user.id}/',
                                  {'confirm_name': name}, content_type='application/json',
                                  **(auth or self.auth))

    # -- the directory listing ----------------------------------------------
    def test_everyone_is_listed_not_just_the_first_screenful(self):
        """An HRMS sync took the directory past the old 500-row cap, and the
        people beyond it simply weren't in the console - not searchable, not
        grantable, and with nothing on screen to say they'd been left out."""
        PortalUser.objects.bulk_create([
            PortalUser(email=f'p{i}@apisindia.com', employee_code=f'X{i}', name=f'Person {i}')
            for i in range(600)
        ])
        r = self.client.get('/api/accounts/portal/admin/users/', **self.auth)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data['total'], 602)
        self.assertEqual(len(r.data['users']), 602)
        self.assertFalse(r.data['truncated'])

    def test_tool_coverage_counts_everyone_not_the_rows_that_loaded(self):
        """The count sat next to a percentage of the whole company, so counting
        the loaded page instead quietly understated it."""
        PortalUser.objects.create(email='a@apisindia.com', employee_code='A9',
                                  name='A', app_access=['tada'])
        PortalUser.objects.create(email='b@apisindia.com', employee_code='B9',
                                  name='B', app_access=['tada', 'home'])
        r = self.client.get('/api/accounts/portal/admin/users/', **self.auth)
        by_key = {a['key']: a['can_open'] for a in r.data['apps']}
        # Two granted, plus the superadmin who can open everything.
        self.assertEqual(by_key['tada'], 3)
        # 'home' for one of them, the pre-existing E1, and the superadmin.
        self.assertEqual(by_key['home'], 3)

    # -- editing someone ----------------------------------------------------
    def test_an_address_can_be_corrected(self):
        """A mistyped address locks that person out with no clue why."""
        r = self.patch(self.other, {'email': 'Correct@apisindia.com'})
        self.assertEqual(r.status_code, 200, r.content)
        self.other.refresh_from_db()
        self.assertEqual(self.other.email, 'correct@apisindia.com')

    def test_two_people_cannot_share_an_address(self):
        r = self.patch(self.other, {'email': SUPERADMIN_BOOTSTRAP_EMAIL})
        self.assertEqual(r.status_code, 400)

    def test_a_malformed_address_is_refused(self):
        r = self.patch(self.other, {'email': 'not-an-address'})
        self.assertEqual(r.status_code, 400)

    def test_the_founding_address_is_fixed(self):
        """The bootstrap account is recognised by its address; change it and
        the way back into an empty portal is gone."""
        r = self.patch(self.admin, {'email': 'elsewhere@apisindia.com'})
        self.assertEqual(r.status_code, 400)

    def test_details_can_be_edited(self):
        r = self.patch(self.other, {'name': 'New Name', 'designation': 'Manager',
                                    'department': 'Sales', 'employee_code': 'E99'})
        self.assertEqual(r.status_code, 200, r.content)
        self.other.refresh_from_db()
        self.assertEqual((self.other.name, self.other.employee_code), ('New Name', 'E99'))

    # -- adding and removing ------------------------------------------------
    def test_a_person_can_be_added_by_hand(self):
        r = self.post('users/', {'email': 'new@apisindia.com', 'name': 'New Joiner',
                                 'employee_code': 'E2', 'app_access': ['home', 'tada']})
        self.assertEqual(r.status_code, 200, r.content)
        u = PortalUser.objects.get(email='new@apisindia.com')
        self.assertEqual(u.app_access, ['home', 'tada'])

    def test_adding_with_no_tools_grants_no_tools(self):
        """An empty list is a deliberate "grant nothing". It used to be read as
        "not specified" and silently handed over the three defaults - so an
        administrator who unticked everything got the opposite of what they
        asked for."""
        r = self.post('users/', {'email': 'none@apisindia.com', 'name': 'No Tools',
                                 'employee_code': 'E5', 'app_access': []})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(PortalUser.objects.get(email='none@apisindia.com').app_access, [])

    def test_adding_without_mentioning_tools_uses_the_defaults(self):
        """Not saying anything is different from saying none."""
        r = self.post('users/', {'email': 'def@apisindia.com', 'name': 'Defaults',
                                 'employee_code': 'E6'})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(PortalUser.objects.get(email='def@apisindia.com').app_access)

    def test_removing_needs_the_name_typed(self):
        """A yes/no dialog is muscle memory; typing the name is not."""
        r = self.remove(self.other, 'wrong')
        self.assertEqual(r.status_code, 400)
        self.assertTrue(PortalUser.objects.filter(id=self.other.id).exists())

    def test_removing_works_with_the_right_name(self):
        r = self.remove(self.other, 'some one')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertFalse(PortalUser.objects.filter(id=self.other.id).exists())

    def test_the_founding_account_cannot_be_removed(self):
        r = self.remove(self.admin, self.admin.name)
        self.assertEqual(r.status_code, 400)

    def test_removing_an_hrms_person_warns_they_come_back(self):
        self.other.from_hrms = True
        self.other.save()
        r = self.remove(self.other, self.other.name)
        self.assertTrue(r.json()['warning'],
                        'silently reappearing on the next sync is worse than a warning')

    # -- many at once -------------------------------------------------------
    def test_a_tool_can_be_granted_to_several_people(self):
        third = PortalUser.objects.create(email='c@apisindia.com', employee_code='E3',
                                          name='Third', app_access=[])
        r = self.post('bulk-access/', {'user_ids': [self.other.id, third.id],
                                       'action': 'grant', 'app': 'tada'})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['changed'], 2)
        for u in (self.other, third):
            u.refresh_from_db()
            self.assertIn('tada', u.app_access)

    def test_revoking_in_bulk(self):
        self.post('bulk-access/', {'user_ids': [self.other.id], 'action': 'grant', 'app': 'tada'})
        self.post('bulk-access/', {'user_ids': [self.other.id], 'action': 'revoke', 'app': 'tada'})
        self.other.refresh_from_db()
        self.assertNotIn('tada', self.other.app_access)

    def test_an_unknown_tool_is_refused(self):
        r = self.post('bulk-access/', {'user_ids': [self.other.id],
                                       'action': 'grant', 'app': 'not-a-tool'})
        self.assertEqual(r.status_code, 400)

    def test_bulk_disable_skips_the_founding_account(self):
        r = self.post('bulk-access/', {'user_ids': [self.admin.id, self.other.id],
                                       'action': 'disable'})
        self.assertEqual(r.status_code, 200, r.content)
        self.admin.refresh_from_db()
        self.other.refresh_from_db()
        self.assertTrue(self.admin.is_active, 'the way back in must survive a bulk action')
        self.assertFalse(self.other.is_active)
        self.assertTrue(r.json()['skipped'])

    def test_none_of_this_is_open_to_a_normal_user(self):
        plain = PortalUser.objects.create(email='p@apisindia.com', employee_code='E4',
                                          name='Plain')
        auth = {'HTTP_AUTHORIZATION': f'Bearer {PortalSession.start(plain)}'}
        self.assertEqual(self.client.patch(
            f'/api/accounts/portal/admin/users/{self.other.id}/', {'name': 'Hacked'},
            content_type='application/json', **auth).status_code, 403)
        self.assertEqual(self.remove(self.other, 'Some One', auth).status_code, 403)
        self.assertEqual(self.client.post(
            '/api/accounts/portal/admin/bulk-access/',
            {'user_ids': [self.other.id], 'action': 'grant', 'app': 'tada'},
            content_type='application/json', **auth).status_code, 403)


class FakeResponse:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status_code = status
        self.text = str(payload)[:300]

    def json(self):
        return self._payload


@override_settings(POCKET_HRMS_TOKEN='test-token', POCKET_HRMS_BASE_URL='https://hrms.example')
class HrmsFieldDiscovery(TestCase):
    """The vendor's own recommended fix for the "wrong field name" problem:
    call the API with no EmployeeFields header, and it returns whatever
    columns are actually configured for this tenant. Guessing at EmailId vs
    Email is what caused the original sync failures.
    """

    def test_a_normal_call_asks_for_the_configured_fields(self):
        with mock.patch('accounts.services.hrms.requests.get') as get:
            get.return_value = FakeResponse([])
            hrms.fetch_page(take=5, fields=['Id', 'Code'])
        headers = get.call_args.kwargs['headers']
        self.assertEqual(headers['EmployeeFields'], 'Id,Code')

    def test_fields_none_omits_the_header_entirely(self):
        """Not an empty header - genuinely absent, which is what makes this
        the discovery call rather than a request for zero columns."""
        with mock.patch('accounts.services.hrms.requests.get') as get:
            get.return_value = FakeResponse([])
            hrms.fetch_page(take=5, fields=None)
        headers = get.call_args.kwargs['headers']
        self.assertNotIn('EmployeeFields', headers)

    def test_discover_fields_reads_back_whatever_the_tenant_actually_has(self):
        """The whole point: this tenant might call it OfficialEmail, not
        EmailId or Email - discovery is how that gets found out instead of
        guessed at."""
        sample = [{'Id': '1', 'Code': 'E1', 'OfficialEmail': 'a@apisindia.com'},
                  {'Id': '2', 'Code': 'E2', 'OfficialEmail': 'b@apisindia.com',
                   'MobileNo': '9999999999'}]
        with mock.patch('accounts.services.hrms.requests.get') as get:
            get.return_value = FakeResponse(sample)
            columns, rows = hrms.discover_fields(sample_size=2)
        self.assertEqual(columns, ['Code', 'Id', 'MobileNo', 'OfficialEmail'])
        self.assertEqual(rows, sample)
        # And the call that produced it used no EmployeeFields header.
        self.assertNotIn('EmployeeFields', get.call_args.kwargs['headers'])

    def test_a_configured_override_replaces_the_guessed_defaults(self):
        """Once discover_fields() has told someone the real names, they go in
        POCKET_HRMS_EMPLOYEE_FIELDS rather than a code change."""
        with override_settings(POCKET_HRMS_EMPLOYEE_FIELDS='Id,OfficialEmail,MobileNo'):
            fields = hrms._configured_fields()
        self.assertEqual(fields, ['Id', 'OfficialEmail', 'MobileNo'])

    def test_modified_date_is_sent_as_a_range_not_an_iso_date(self):
        """The vendor's own doc example (a bare ISO date) 400s. Confirmed
        correct by their support after we reported it - pinned here so a
        future "helpful" cleanup cannot quietly revert it."""
        with mock.patch('accounts.services.hrms.requests.get') as get:
            get.return_value = FakeResponse([])
            hrms.fetch_page(modified_since=date(2026, 1, 1), fields=['Id'])
        sent = get.call_args.kwargs['headers']['ModifiedDate']
        self.assertRegex(sent, r'^\d{2}/\d{2}/\d{4} - \d{2}/\d{2}/\d{4}$')
        self.assertTrue(sent.startswith('01/01/2026'))

    def test_a_500_is_reported_as_an_auth_problem_not_a_server_crash(self):
        """Their own quirk: an unauthenticated or bad-token call answers 500,
        not 401/403."""
        with mock.patch('accounts.services.hrms.requests.get') as get:
            get.return_value = FakeResponse({}, status=500)
            with self.assertRaises(hrms.HrmsError) as e:
                hrms.fetch_page(fields=['Id'])
        self.assertIn('token', str(e.exception).lower())


@override_settings(POCKET_HRMS_TOKEN='test-token', POCKET_HRMS_BASE_URL='https://hrms.example')
class HrmsLiveTenantQuirks(TestCase):
    """Behaviour confirmed against APIS's real Pocket HRMS tenant on
    09-09-2026, after their support explained the empty responses.

    Every case here is something that returns a cheerful 200 OK while being
    completely wrong, which is exactly the kind of thing a test has to hold
    down - none of it fails loudly on its own.
    """

    def test_paging_starts_at_one_because_offset_zero_returns_nothing(self):
        """The bug that made this look like a bad token for weeks: OffSet=0 is
        a valid request that answers 200 with an empty list."""
        with mock.patch('accounts.services.hrms.requests.get') as get:
            get.return_value = FakeResponse([])
            hrms.fetch_page(fields=['Id'])
        self.assertEqual(get.call_args.kwargs['headers']['OffSet'], '1')

    def test_fetch_all_keeps_paging_from_one_not_zero(self):
        pages = [FakeResponse([{'Code': f'E{i}'} for i in range(hrms.PAGE_SIZE)]),
                 FakeResponse([{'Code': 'last'}])]
        with mock.patch('accounts.services.hrms.requests.get', side_effect=pages) as get:
            rows = hrms.fetch_all(fields=['Code'])
        self.assertEqual(len(rows), hrms.PAGE_SIZE + 1)
        offsets = [c.kwargs['headers']['OffSet'] for c in get.call_args_list]
        self.assertEqual(offsets, ['1', str(1 + hrms.PAGE_SIZE)])

    def test_only_live_counts_as_employed(self):
        """EmpStatus is a word, and every other word means "has left"."""
        self.assertTrue(hrms._is_active({'EmpStatus': 'Live'}))
        for gone in ('Resignation', 'Separation', 'Suspension',
                     'Termination', 'Abscond', 'Expired', 'Other'):
            self.assertFalse(hrms._is_active({'EmpStatus': gone}), gone)

    def test_lookup_columns_read_the_name_never_the_numeric_id(self):
        """Department comes back twice - 37 and "SALES (MT)". Storing the
        number would look like data and read like nonsense."""
        row = {'Department': 37, 'DepartmentString': 'SALES (MT)'}
        self.assertEqual(hrms._resolved(row, 'Department'), 'SALES (MT)')
        # And with no resolved name, blank rather than the id.
        self.assertEqual(hrms._resolved({'Department': 37}, 'Department'), '')

    def test_the_raw_id_columns_are_still_requested(self):
        """DepartmentString is null unless Department is asked for alongside
        it. Dropping the ids as "unused" silently blanks every department."""
        for base in ('Department', 'Designation', 'Location'):
            self.assertIn(base, hrms._DEFAULT_FIELDS)
            self.assertIn(f'{base}String', hrms._DEFAULT_FIELDS)

    def test_a_whole_name_in_fname_survives_intact(self):
        """This tenant puts the entire name in FName and leaves LName empty."""
        self.assertEqual(hrms._name_of({'FName': 'Ankit Kumar Sharma'}),
                         'Ankit Kumar Sharma')
        self.assertEqual(hrms._name_of({'FName': 'Kishan', 'LName': 'Singh'}),
                         'Kishan Singh')

    def _sync(self, rows):
        with mock.patch('accounts.services.hrms.fetch_all', return_value=rows):
            return hrms.sync_employees(triggered_by='test')

    def test_a_leaver_with_no_account_is_counted_not_imported(self):
        """Two thirds of the feed is ex-staff. Importing them would bury the
        people who actually work here."""
        log = self._sync([
            {'Code': 'E1', 'FName': 'Still Here', 'Email': 'here@apisindia.com',
             'EmpStatus': 'Live'},
            {'Code': 'E2', 'FName': 'Long Gone', 'Email': 'gone@apisindia.com',
             'EmpStatus': 'Resignation'},
        ])
        self.assertEqual(log.created, 1)
        self.assertEqual(log.skipped_leavers, 1)
        self.assertTrue(PortalUser.objects.filter(employee_code='E1').exists())
        self.assertFalse(PortalUser.objects.filter(employee_code='E2').exists())

    def test_two_people_sharing_an_email_do_not_overwrite_each_other(self):
        """Real in APIS's data - two field staff share one gmail. Email is the
        unique login identity and the sync falls back to matching on it, so the
        second row used to take over the first person's account and employee
        code, and one of them lost their login silently."""
        log = self._sync([
            {'Code': 'SL01', 'FName': 'First Person', 'Email': 'shared@gmail.com',
             'EmpStatus': 'Live'},
            {'Code': 'SL02', 'FName': 'Second Person', 'Email': 'shared@gmail.com',
             'EmpStatus': 'Live'},
        ])
        self.assertEqual(log.created, 1)
        self.assertEqual(log.skipped_duplicate_email, 1)
        # The first one keeps the account, untouched.
        u = PortalUser.objects.get(email='shared@gmail.com')
        self.assertEqual(u.employee_code, 'SL01')
        self.assertEqual(u.name, 'First Person')
        # And the clash names both codes, so it can actually be fixed upstream.
        self.assertIn('SL01', log.message)
        self.assertIn('SL02', log.message)
        self.assertIn('shared@gmail.com', log.message)

    def test_a_grade_longer_than_the_column_is_shortened_not_fatal(self):
        """What actually happened on 12-10-2026: somebody entered a grade
        longer than the column and MySQL refused the write, which rolled back
        all 2,410 rows. Twice a day, until it was noticed."""
        long_grade = 'Senior Management Grade Two (Corporate Office)'
        self.assertGreater(len(long_grade), 20)   # the old limit
        log = self._sync([
            {'Code': 'E1', 'FName': 'Big Title', 'Email': 'big@apisindia.com',
             'EmpStatus': 'Live', 'GradeString': long_grade},
        ])
        self.assertTrue(log.ok)
        self.assertEqual(log.created, 1)
        u = PortalUser.objects.get(employee_code='E1')
        limit = PortalUser._meta.get_field('grade').max_length
        self.assertEqual(u.grade, long_grade[:limit])
        # Everything else about the person still updated.
        self.assertEqual(u.name, 'Big Title')

    def test_an_over_long_value_is_named_in_the_log_not_silently_cut(self):
        log = self._sync([
            {'Code': 'E1', 'FName': 'X', 'Email': 'x@apisindia.com', 'EmpStatus': 'Live',
             'DesignationString': 'D' * 400},
        ])
        self.assertIn('E1', log.message)
        self.assertIn('designation', log.message)

    def test_one_row_the_database_refuses_does_not_cost_the_other_2409(self):
        """The real damage was never the bad row. It was the rollback: one
        refusal ended the transaction, so every other employee stopped being
        updated and the directory froze on whatever it last held."""
        from django.db import DatabaseError

        real_save = PortalUser.save

        def save(self, *a, **kw):
            if self.employee_code == 'BAD':
                raise DatabaseError("Data too long for column 'grade' at row 1")
            return real_save(self, *a, **kw)

        with mock.patch.object(PortalUser, 'save', save):
            log = self._sync([
                {'Code': 'E1', 'FName': 'First', 'Email': 'first@apisindia.com',
                 'EmpStatus': 'Live'},
                {'Code': 'BAD', 'FName': 'Trouble', 'Email': 'bad@apisindia.com',
                 'EmpStatus': 'Live'},
                {'Code': 'E2', 'FName': 'Third', 'Email': 'third@apisindia.com',
                 'EmpStatus': 'Live'},
            ])

        self.assertTrue(log.ok)
        self.assertEqual(log.skipped_bad_row, 1)
        self.assertEqual(log.created, 2)
        # The rows either side of the bad one are in the database.
        self.assertTrue(PortalUser.objects.filter(employee_code='E1').exists())
        self.assertTrue(PortalUser.objects.filter(employee_code='E2').exists())
        self.assertFalse(PortalUser.objects.filter(employee_code='BAD').exists())
        # And the bad row is named, so it can be fixed upstream.
        self.assertIn('BAD', log.message)
        self.assertIn('bad@apisindia.com', log.message)

    def test_a_leaver_who_already_had_an_account_is_deactivated_not_skipped(self):
        """The other half of the rule: history stays attributable for anyone
        who ever actually used the portal."""
        PortalUser.objects.create(employee_code='E9', email='was@apisindia.com',
                                  name='Was Here', is_active=True, from_hrms=True)
        log = self._sync([{'Code': 'E9', 'FName': 'Was Here',
                           'Email': 'was@apisindia.com', 'EmpStatus': 'Resignation'}])
        self.assertEqual(log.skipped_leavers, 0)
        self.assertEqual(log.updated, 1)
        u = PortalUser.objects.get(employee_code='E9')
        self.assertFalse(u.is_active)


class Celebrations(TestCase):
    """Birthdays, anniversaries and new joiners on the home dashboard."""

    def setUp(self):
        self.me = PortalUser.objects.create(
            email='me@apisindia.com', employee_code='ME', name='Me')
        self.auth = {'HTTP_AUTHORIZATION': f'Bearer {PortalSession.start(self.me)}'}
        self.today = timezone.localtime(timezone.now(), IST).date()

    def get(self):
        return self.client.get('/api/accounts/portal/celebrations/', **self.auth).data

    def person(self, name, *, born=None, joined=None, active=True):
        return PortalUser.objects.create(
            email=f'{name.lower().replace(" ", "")}@apisindia.com',
            employee_code=name.upper()[:8], name=name, is_active=active,
            date_of_birth=born, date_of_joining=joined)

    def test_signing_in_is_required(self):
        """This is colleagues' personal dates - not something to serve to the
        open internet."""
        r = self.client.get('/api/accounts/portal/celebrations/')
        self.assertEqual(r.status_code, 401)

    def test_a_leaver_never_appears(self):
        """The mistake nobody forgets: the intranet wishing a happy birthday to
        someone who left last month."""
        soon = self.today + timedelta(days=3)
        self.person('Still Here', born=date(1990, soon.month, soon.day))
        self.person('Long Gone', born=date(1990, soon.month, soon.day), active=False)
        names = [b['name'] for b in self.get()['birthdays']]
        self.assertIn('Still Here', names)
        self.assertNotIn('Long Gone', names)

    def test_a_birthday_next_month_wraps_the_year(self):
        """On 29 December a 3 January birthday is 5 days away, not 360 - so
        comparing whole dates rather than month-and-day empties the widget
        every year end."""
        ahead = self.today + timedelta(days=5)
        self.person('Wraps Around', born=date(1985, ahead.month, ahead.day))
        rows = self.get()['birthdays']
        self.assertEqual([r['name'] for r in rows], ['Wraps Around'])
        self.assertEqual(rows[0]['days_away'], 5)

    def test_a_birthday_that_has_passed_is_not_shown(self):
        gone_by = self.today - timedelta(days=5)
        self.person('Last Week', born=date(1985, gone_by.month, gone_by.day))
        self.assertEqual(self.get()['birthdays'], [])

    def test_a_birth_year_is_never_sent_to_the_browser(self):
        """Stored because anniversaries need a year to count from. A
        colleague's age is still nobody's business on a dashboard."""
        soon = self.today + timedelta(days=2)
        self.person('Private Person', born=date(1979, soon.month, soon.day))
        row = self.get()['birthdays'][0]
        self.assertNotIn('1979', str(row))
        self.assertNotIn('79', row['date'])

    def test_an_anniversary_counts_the_years(self):
        soon = self.today + timedelta(days=4)
        self.person('Five Years', joined=date(soon.year - 5, soon.month, soon.day))
        row = self.get()['anniversaries'][0]
        self.assertEqual(row['years'], 5)

    def test_someone_who_joined_this_year_has_no_anniversary_yet(self):
        """A first anniversary has not happened; listing it as '0 years' reads
        as a bug to everyone who sees it."""
        soon = self.today + timedelta(days=4)
        self.person('Brand New', joined=date(soon.year, soon.month, soon.day))
        self.assertEqual(self.get()['anniversaries'], [])

    def test_new_joiners_look_backwards_not_forwards(self):
        self.person('Joined Recently', joined=self.today - timedelta(days=3))
        self.person('Joined Ages Ago', joined=self.today - timedelta(days=200))
        names = [j['name'] for j in self.get()['new_joiners']]
        self.assertEqual(names, ['Joined Recently'])

    def test_the_card_reaches_back_a_month_not_a_week(self):
        """A week is empty most weeks on a company this size, and a card that
        is usually blank reads as broken. Checked 14-10-2026: 19 people had
        joined in the previous month and the card showed none of them."""
        self.person('Joined Three Weeks Ago', joined=self.today - timedelta(days=21))
        self.person('Joined Five Weeks Ago', joined=self.today - timedelta(days=35))
        names = [j['name'] for j in self.get()['new_joiners']]
        self.assertIn('Joined Three Weeks Ago', names)
        self.assertNotIn('Joined Five Weeks Ago', names)

    def every(self):
        return self.client.get('/api/accounts/portal/celebrations/?scope=all',
                               **self.auth).data

    def test_view_all_stops_at_the_month_end(self):
        """Not a rolling window - "who else this month" is the question, so
        next month belongs to the next list, not this one."""
        import calendar
        last = calendar.monthrange(self.today.year, self.today.month)[1]
        month_end = date(self.today.year, self.today.month, last)
        for b in self.every()['birthdays']:
            self.assertLessEqual(b['days_away'], (month_end - self.today).days)

    def test_new_joiners_are_recent_only(self):
        """Everyone who ever joined is not a list of new joiners - it is the
        staff list in date order, which is not what the heading promises."""
        self.person('Joined Recently', joined=self.today - timedelta(days=10))
        self.person('Joined Long Ago', joined=self.today - timedelta(days=90))
        names = [j['name'] for j in self.every()['new_joiners']]
        self.assertIn('Joined Recently', names)
        self.assertNotIn('Joined Long Ago', names)

    def test_view_all_never_hides_a_joiner_the_card_is_showing(self):
        """View all ran on the calendar month while the card ran on a rolling
        window, so for most of any month the full list held FEWER people than
        the card beside it."""
        self.person('Joined Before The First', joined=self.today - timedelta(days=20))
        on_card = [j['name'] for j in self.get()['new_joiners']]
        in_list = [j['name'] for j in self.every()['new_joiners']]
        self.assertIn('Joined Before The First', on_card)
        for name in on_card:
            self.assertIn(name, in_list)

    def test_view_all_still_hides_leavers(self):
        """Widening the window must not widen who is in it."""
        self.person('Gone For Good', born=date(1990, 12, 31),
                    joined=date(self.today.year, 1, 2), active=False)
        every = self.every()
        self.assertNotIn('Gone For Good', [b['name'] for b in every['birthdays']])
        self.assertNotIn('Gone For Good', [j['name'] for j in every['new_joiners']])

    def test_has_data_separates_quiet_month_from_no_feed(self):
        """An empty widget means two opposite things - nobody has a birthday
        this month, or HRMS has never run - and they must not look alike."""
        self.assertFalse(self.get()['has_data'])
        self.person('Someone', born=date(1990, 1, 1))
        self.assertTrue(self.get()['has_data'])


class ShareTicker(TestCase):
    """The BSE price on the dashboard banner.

    Every test here mocks the network. The point is the caching and the
    failure behaviour, not Yahoo.
    """

    def setUp(self):
        from django.core.cache import cache
        from accounts.services import stock
        self.stock = stock
        cache.clear()

    def reply(self, price, prev):
        r = mock.Mock(status_code=200)
        r.json.return_value = {'chart': {'result': [
            {'meta': {'regularMarketPrice': price, 'chartPreviousClose': prev}}]}}
        return r

    def test_a_rise_and_a_fall_both_read_as_movement(self):
        with mock.patch('accounts.services.stock.requests.get',
                        return_value=self.reply(52.24, 51.72)):
            up = self.stock.ticker()
        self.assertEqual(up['change_pct'], '+1.01%')
        self.assertTrue(up['trend_up'])

        from django.core.cache import cache
        cache.clear()
        with mock.patch('accounts.services.stock.requests.get',
                        return_value=self.reply(52.24, 52.72)):
            down = self.stock.ticker()
        # Signed both ways - a bare "0.91%" reads as a fact about the price
        # rather than a movement, and the banner colours off this.
        self.assertEqual(down['change_pct'], '-0.91%')
        self.assertFalse(down['trend_up'])

    def test_the_price_is_fetched_once_not_once_per_visitor(self):
        """~660 people load this dashboard. One upstream call per view would
        be rude to Yahoo and slow for everyone."""
        with mock.patch('accounts.services.stock.requests.get',
                        return_value=self.reply(52.24, 52.0)) as get:
            for _ in range(20):
                self.stock.ticker()
        self.assertEqual(get.call_count, 1)

    def test_upstream_failure_serves_the_last_price_and_admits_it(self):
        """A stale price beats a blank banner - but it must not be passed off
        as today's."""
        with mock.patch('accounts.services.stock.requests.get',
                        return_value=self.reply(52.24, 52.0)):
            self.stock.ticker()

        from django.core.cache import cache
        cache.delete(self.stock.FRESH_KEY)          # fresh window expires
        with mock.patch('accounts.services.stock.requests.get',
                        side_effect=Exception('yahoo down')):
            out = self.stock.ticker()
        self.assertIn('52.24', out['quote'])
        self.assertTrue(out['stale'])

    def test_a_stale_reading_is_not_cached_as_fresh(self):
        """Otherwise one outage pins an old number up for the next 15 minutes
        even after upstream recovers."""
        with mock.patch('accounts.services.stock.requests.get',
                        return_value=self.reply(52.24, 52.0)):
            self.stock.ticker()
        from django.core.cache import cache
        cache.delete(self.stock.FRESH_KEY)
        with mock.patch('accounts.services.stock.requests.get',
                        side_effect=Exception('down')):
            self.stock.ticker()
        self.assertIsNone(cache.get(self.stock.FRESH_KEY))

    def test_no_price_at_all_shows_no_price_rather_than_a_made_up_one(self):
        with mock.patch('accounts.services.stock.requests.get',
                        side_effect=Exception('down')):
            out = self.stock.ticker()
        self.assertTrue(out['unavailable'])
        self.assertEqual(out['quote'], '')
        self.assertTrue(out['tagline'])      # the banner still says something

    def test_a_bad_response_never_takes_the_dashboard_down(self):
        """This feeds a decorative banner. Nothing it does is worth a 500 on
        the page everyone lands on."""
        for bad in (mock.Mock(status_code=503),
                    mock.Mock(status_code=200, **{'json.return_value': {'nope': 1}})):
            from django.core.cache import cache
            cache.clear()
            with mock.patch('accounts.services.stock.requests.get', return_value=bad):
                self.assertTrue(self.stock.ticker()['unavailable'])

    def test_the_endpoint_needs_a_session(self):
        self.assertEqual(self.client.get('/api/accounts/portal/ticker/').status_code, 401)


class SyncHrmsCommand(TestCase):
    """The management command a cron job runs. No token exists to test the
    real Pocket HRMS call, so sync_employees itself is mocked here - what
    matters for a scheduled job is that it never crashes with a traceback,
    that a real failure still exits non-zero for cron's own monitoring to see,
    and that success is logged the same way a manual click is.
    """

    @override_settings(POCKET_HRMS_TOKEN='')
    def test_an_unconfigured_token_exits_cleanly_not_as_an_error(self):
        """A cron job must not treat "nobody has set this up yet" as a
        failure worth paging anyone about."""
        out = io.StringIO()
        call_command('sync_hrms', stdout=out)
        self.assertIn('not configured', out.getvalue())

    @override_settings(POCKET_HRMS_TOKEN='test-token')
    def test_a_successful_sync_is_logged_same_as_a_manual_one(self):
        fake_log = HrmsSyncLog.objects.create(
            triggered_by='cron', ok=True, fetched=3, created=1, updated=2,
            message='1 created, 2 updated, 0 deactivated, 0 skipped (no email).')
        with mock.patch('accounts.services.hrms.sync_employees', return_value=fake_log) as m:
            out = io.StringIO()
            call_command('sync_hrms', stdout=out)
        self.assertEqual(m.call_args.kwargs['triggered_by'], 'cron')
        self.assertIn('1 created', out.getvalue())

    @override_settings(POCKET_HRMS_TOKEN='test-token')
    def test_a_real_failure_exits_non_zero_for_cron_to_notice(self):
        with mock.patch('accounts.services.hrms.sync_employees',
                        side_effect=hrms.HrmsError('token rejected')):
            with self.assertRaises(CommandError):
                call_command('sync_hrms')

    @override_settings(POCKET_HRMS_TOKEN='test-token')
    def test_since_days_is_passed_through_as_a_date(self):
        with mock.patch('accounts.services.hrms.sync_employees') as m:
            m.return_value = HrmsSyncLog.objects.create(triggered_by='cron', ok=True,
                                                         message='ok')
            call_command('sync_hrms', '--since-days', '2')
        self.assertIsNotNone(m.call_args.kwargs['modified_since'])

    @override_settings(POCKET_HRMS_TOKEN='test-token')
    def test_without_since_days_it_runs_the_full_unfiltered_sync(self):
        """The scheduled job's whole point includes catching leavers, and that
        only happens on a full sync - modified_since must default to None,
        not to "today" or some other accidental value."""
        with mock.patch('accounts.services.hrms.sync_employees') as m:
            m.return_value = HrmsSyncLog.objects.create(triggered_by='cron', ok=True,
                                                         message='ok')
            call_command('sync_hrms')
        self.assertIsNone(m.call_args.kwargs['modified_since'])


class YourOwnProfile(TestCase):
    """The HRMS feed carries far more than the portal was keeping, and the one
    screen where showing it raises no question at all is your own."""

    def setUp(self):
        self.me = PortalUser.objects.create(
            employee_code='SL02930', email='suresh@apisindia.com',
            name='A. Suresh Goud', designation='Sales Representative',
            department='General Trade', category='Sales', grade='O2',
            location='Hyderabad', office_mobile='9000000001',
            date_of_joining=date(2025, 1, 1), date_of_birth=date(1988, 3, 6),
            reporting_manager_code='SL00001', from_hrms=True)
        PortalUser.objects.create(employee_code='SL00001', email='mgr@apisindia.com',
                                  name='Ravi Manager', from_hrms=True)
        self.other = PortalUser.objects.create(
            employee_code='SL09999', email='other@apisindia.com', name='Somebody Else')

    def profile(self, user):
        token = PortalSession.start(user)
        return self.client.get('/api/accounts/portal/profile/',
                               HTTP_AUTHORIZATION=f'Bearer {token}')

    def test_it_returns_your_own_record(self):
        d = self.profile(self.me).json()['profile']
        self.assertEqual(d['name'], 'A. Suresh Goud')
        self.assertEqual(d['employee_code'], 'SL02930')
        self.assertEqual(d['designation'], 'Sales Representative')
        self.assertEqual(d['category'], 'Sales')
        self.assertEqual(d['office_mobile'], '9000000001')

    def test_it_resolves_the_reporting_line_to_a_name(self):
        self.assertEqual(self.profile(self.me).json()['profile']['manager'], 'Ravi Manager')

    def test_it_says_how_long_they_have_been_here(self):
        self.assertTrue(self.profile(self.me).json()['profile']['served'])

    def test_the_birthday_is_a_whole_date(self):
        """On your own record. The rule about hiding the year is about the
        celebrations feed, which shows everybody's to everybody."""
        self.assertEqual(self.profile(self.me).json()['profile']['birthday'],
                         '06 Mar 1988')

    def test_tenure_counts_calendar_months(self):
        self.me.date_of_joining = timezone.localdate().replace(year=timezone.localdate().year - 2)
        self.me.save()
        self.assertEqual(self.profile(self.me).json()['profile']['served'], '2 years')

    def test_it_leaves_out_the_grade(self):
        self.assertNotIn('O2', str(self.profile(self.me).json()['profile']))

    def test_there_is_no_way_to_ask_for_somebody_else(self):
        token = PortalSession.start(self.me)
        r = self.client.get(
            f'/api/accounts/portal/profile/?user_id={self.other.id}'
            f'&employee_code={self.other.employee_code}',
            HTTP_AUTHORIZATION=f'Bearer {token}')
        self.assertEqual(r.json()['profile']['name'], 'A. Suresh Goud')

    def test_it_is_not_public(self):
        self.assertEqual(self.client.get('/api/accounts/portal/profile/').status_code, 401)


class WhatTheFilteredEndpointGivesUs(TestCase):
    """Pocket HRMS's answers of 15-10-2026, each one a thing we had wrong.

    Three columns we had written off as "not available on this tenant" were
    only missing because of how we were asking, and a duplicate we had been
    working around in code was only there because we asked for the whole
    history instead of today's staff.
    """

    def test_the_grade_arrives_under_a_name_we_were_not_reading(self):
        """GRADE on the filtered endpoint, with the value in it -- no String
        partner. We were reading GradeString, which that endpoint does not
        send, so every grade came through empty."""
        from accounts.services import hrms
        self.assertEqual(hrms._grade({'GRADE': '05'}), '05')
        self.assertEqual(hrms._grade({'GRADE': 'M4'}), 'M4')
        # The old endpoint's spelling still works, so switching back cannot
        # silently empty a column PMS reads.
        self.assertEqual(hrms._grade({'GradeString': 'O2'}), 'O2')
        self.assertEqual(hrms._grade({}), '')

    def test_the_reporting_manager_is_split_into_a_code_and_a_name(self):
        """It arrives as one string: "(HO0235)Pankaj Tripathi". The code is
        what joins a person to their manager; the name is what a screen
        shows; the string holding both is no use for either."""
        from accounts.services import hrms
        self.assertEqual(hrms._manager({'PocketReportingManager': '(HO0235)Pankaj Tripathi'}),
                         ('HO0235', 'Pankaj Tripathi'))
        # Mapped to nobody: empty, not a stray bracket.
        self.assertEqual(hrms._manager({'PocketReportingManager': ''}), ('', ''))
        self.assertEqual(hrms._manager({}), ('', ''))
        # A name with no code is kept as a name rather than thrown away.
        self.assertEqual(hrms._manager({'PocketReportingManager': 'Pankaj Tripathi'}),
                         ('', 'Pankaj Tripathi'))

    def test_the_sync_asks_for_current_staff_and_stores_both_halves(self):
        from accounts.services import hrms
        with mock.patch('accounts.services.hrms.fetch_all') as fetch:
            fetch.return_value = [{
                'Code': 'HO0149', 'FName': 'Kanchan Juneja', 'EmpStatus': 'Live',
                'Email': 'kanchan@apisindia.com', 'GRADE': '05',
                'PocketReportingManager': '(HO0235)Pankaj Tripathi',
            }]
            hrms.sync_employees(triggered_by='test')
        # Asked for Active only, which is what leaves the separated record out.
        self.assertEqual(fetch.call_args.kwargs['emp_status'], hrms.ACTIVE_ONLY)
        u = PortalUser.objects.get(employee_code='HO0149')
        self.assertEqual(u.grade, '05')
        self.assertEqual(u.reporting_manager_code, 'HO0235')
        self.assertEqual(u.reporting_manager_name, 'Pankaj Tripathi')

    def test_a_short_feed_cannot_switch_off_the_company(self):
        """Asking for Active only means the list IS the staff list, so anyone
        absent has left -- which is right, and is also exactly what half an
        answer from upstream looks like."""
        from accounts.services import hrms
        for i in range(20):
            PortalUser.objects.create(employee_code=f'E{i}', email=f'e{i}@apisindia.com',
                                      name=f'Person {i}', from_hrms=True, is_active=True)
        with mock.patch('accounts.services.hrms.fetch_all') as fetch:
            fetch.return_value = [{'Code': 'E0', 'FName': 'Person 0', 'EmpStatus': 'Live',
                                   'Email': 'e0@apisindia.com'}]
            log = hrms.sync_employees(triggered_by='test')
        self.assertEqual(log.deactivated, 0)
        self.assertEqual(PortalUser.objects.filter(is_active=True).count(), 20)
        self.assertIn('Refused to deactivate', log.message)

    def test_real_leavers_are_still_switched_off(self):
        """The ceiling must not become a reason nobody is ever deactivated."""
        from accounts.services import hrms
        for i in range(20):
            PortalUser.objects.create(employee_code=f'E{i}', email=f'e{i}@apisindia.com',
                                      name=f'Person {i}', from_hrms=True, is_active=True)
        rows = [{'Code': f'E{i}', 'FName': f'Person {i}', 'EmpStatus': 'Live',
                 'Email': f'e{i}@apisindia.com'} for i in range(19)]
        with mock.patch('accounts.services.hrms.fetch_all', return_value=rows):
            log = hrms.sync_employees(triggered_by='test')
        self.assertEqual(log.deactivated, 1)
        self.assertFalse(PortalUser.objects.get(employee_code='E19').is_active)


class TheFieldNamesWeSend(TestCase):
    """Pocket HRMS answers 200 and quietly leaves out a column it does not
    recognise, so a wrong spelling in the REQUEST looks exactly like data the
    tenant does not hold. That is how GRADE stayed empty for months, and on
    15-10-2026 it cost a second run: asked for as PocketReportingManager, one
    employee in 703 came back with a manager; their own example asks for
    POCKETREPORTINGMANAGER."""

    def test_both_spellings_of_the_manager_column_are_asked_for(self):
        from accounts.services import hrms
        asked = {f.upper() for f in hrms.EMPLOYEE_FIELDS}
        self.assertIn('POCKETREPORTINGMANAGER', asked)
        self.assertIn('GRADE', asked)
        # The exact capitalisation their example uses must be in the list as
        # sent, not merely matched case-insensitively after the fact.
        self.assertIn('POCKETREPORTINGMANAGER', hrms.EMPLOYEE_FIELDS)
        self.assertIn('GRADE', hrms.EMPLOYEE_FIELDS)


class WhereTheReadableValueLives(TestCase):
    """The two Pocket HRMS endpoints disagree, and reading only one of them
    silently empties a column on the other.

    Old endpoint: a numeric id under the plain name, the text under
    "<name>String". Filtered endpoint: no String partner at all, the text in
    the plain column -- confirmed by probe on 15-10-2026, where Category
    answered with values and CategoryString was not a column.
    """

    def test_the_string_partner_is_used_when_it_is_there(self):
        from accounts.services import hrms
        self.assertEqual(
            hrms._resolved({'Department': '37', 'DepartmentString': 'SALES (MT)'},
                           'Department'), 'SALES (MT)')

    def test_the_plain_column_is_used_when_it_carries_the_text(self):
        from accounts.services import hrms
        self.assertEqual(hrms._resolved({'Category': 'Sales'}, 'Category'), 'Sales')
        self.assertEqual(hrms._resolved({'Department': 'ADMIN'}, 'Department'), 'ADMIN')

    def test_a_bare_id_is_never_stored_as_a_name(self):
        """"37" looks like data and reads like nonsense on a screen; a blank
        at least says nothing rather than something wrong."""
        from accounts.services import hrms
        self.assertEqual(hrms._resolved({'Department': '37'}, 'Department'), '')
        self.assertEqual(hrms._resolved({'Department': '0'}, 'Department'), '')
        self.assertEqual(hrms._resolved({}, 'Department'), '')


class PeopleHrmsHasNoAddressFor(TestCase):
    """Six NA-coded staff and 47 others work here and were not in the master.

    They were skipped because the portal signs people in by email and they
    have none. But the directory is what the company counts itself with --
    headcount, departments, reporting lines, birthdays -- and leaving 53
    people out of it to protect a login they were never going to use made
    the master disagree with the company. They are imported now and simply
    cannot sign in until HR fills an address in upstream.
    """

    def _sync(self, rows):
        log = HrmsSyncLog.objects.create(triggered_by='test')
        hrms._write_employees(log, rows, deactivate_missing=False,
                              modified_since=None, emp_status=hrms.ACTIVE_ONLY)
        return log

    @staticmethod
    def _row(code, email='', fname='A Person', status='Live'):
        return {'Code': code, 'Email': email, 'FName': fname, 'EmpStatus': status}

    def test_a_person_with_no_address_is_imported_not_dropped(self):
        log = self._sync([self._row('NA0001', fname='KUNAL PAREWA')])
        u = PortalUser.objects.get(employee_code='NA0001')
        self.assertEqual(u.name, 'KUNAL PAREWA')
        self.assertIsNone(u.email, 'stored as NULL, not an empty string')
        self.assertEqual(log.created, 1)
        self.assertEqual(log.skipped_no_email, 1, 'counted, so HR can be told')

    def test_all_six_arrive_rather_than_collapsing_into_one(self):
        """The trap this fell into, verified by removing the guard.

        The duplicate-email check keys on the address. Keyed on '' as well,
        the first address-less person claims the empty key and every one
        after looks like a duplicate of them: six people arrive as one, five
        counted as clashes. Without the `if email:` guard in
        _write_employees this test fails 1 != 6.
        """
        self._sync([self._row(c) for c in
                    ('NA0001', 'NA0002', 'NA0003', 'NA0004', 'NA0005', 'NA0006')])
        self.assertEqual(PortalUser.objects.filter(employee_code__startswith='NA').count(), 6)

    def test_they_cannot_sign_in_until_there_is_somewhere_to_send_the_code(self):
        self._sync([self._row('NA0001')])
        u = PortalUser.objects.get(employee_code='NA0001')
        self.assertTrue(u.is_active, 'they work here')
        self.assertFalse(u.can_sign_in, 'but there is nowhere to send a code')

    def test_hr_filling_the_address_in_later_completes_the_same_person(self):
        """What happens next, per the plan: HR adds the address in Pocket
        HRMS and the following sync finds them by employee code. One person,
        updated -- not a second record alongside the first."""
        self._sync([self._row('NA0001', fname='KUNAL PAREWA')])
        log = self._sync([self._row('NA0001', email='kunal@apisindia.com',
                                    fname='KUNAL PAREWA')])
        self.assertEqual(log.created, 0)
        self.assertEqual(log.updated, 1)
        self.assertEqual(PortalUser.objects.filter(employee_code='NA0001').count(), 1)
        u = PortalUser.objects.get(employee_code='NA0001')
        self.assertEqual(u.email, 'kunal@apisindia.com')
        self.assertTrue(u.can_sign_in)

    def test_two_real_addresses_that_clash_are_still_refused(self):
        """Letting a blank through must not weaken the check that stops one
        person taking over another's account."""
        log = self._sync([self._row('HO0001', email='same@apisindia.com'),
                          self._row('HO0002', email='same@apisindia.com')])
        self.assertEqual(log.skipped_duplicate_email, 1)
        self.assertEqual(PortalUser.objects.filter(email='same@apisindia.com').count(), 1)

    def test_a_screen_is_given_a_string_never_null(self):
        self._sync([self._row('NA0001')])
        u = PortalUser.objects.get(employee_code='NA0001')
        self.assertEqual(serialize_user(u)['email'], '')
        self.assertIs(serialize_user(u)['can_sign_in'], False)

    def test_a_working_address_is_never_replaced_with_nothing(self):
        """Live has an NA-coded account somebody typed in by hand, with a
        real address, precisely BECAUSE Pocket HRMS holds none. Importing
        the HRMS row must not blank it -- that would take away the login
        created to work around the gap, silently, every night."""
        PortalUser.objects.create(employee_code='NA0005', name='Rainy Chaudhary',
                                  email='rainy@apisindia.com')
        self._sync([self._row('NA0005', fname='RAINY CHAUDHARY')])
        u = PortalUser.objects.get(employee_code='NA0005')
        self.assertEqual(u.email, 'rainy@apisindia.com')
        self.assertTrue(u.can_sign_in)
        self.assertEqual(u.name, 'RAINY CHAUDHARY', 'the rest of the row still updates')


class TheThreePeopleHrmsNamesOnEachRecord(TestCase):
    """HOD, LEAVERE and LEAVEAPP — the column names Pocket HRMS support
    gave on 28-10-2026.

    The names matter more than they look. An unrecognised field name is
    dropped silently with a 200 on this API, so a wrong name and a column
    nobody has filled in produce exactly the same thing: empty for all
    2,400 people. That is how GRADE hid for months, and how HOD looked
    unavailable until they told us it was spelt that way all along.
    """

    def test_all_three_are_asked_for_by_the_names_they_gave(self):
        for name in ('HOD', 'LEAVERE', 'LEAVEAPP'):
            self.assertIn(name, hrms.EMPLOYEE_FIELDS, f'{name} must be requested verbatim')

    def test_each_is_split_into_a_code_and_a_name(self):
        row = {'HOD': '(HO0235)Pankaj Tripathi',
               'LEAVERE': '(HO0101)Hemant Tripathi',
               'LEAVEAPP': '(SL0007)Arun Mishra'}
        self.assertEqual(hrms._person(row, 'HOD'), ('HO0235', 'Pankaj Tripathi'))
        self.assertEqual(hrms._person(row, 'LEAVERE'), ('HO0101', 'Hemant Tripathi'))
        self.assertEqual(hrms._person(row, 'LEAVEAPP'), ('SL0007', 'Arun Mishra'))

    def test_a_plain_name_is_kept_as_the_name_with_no_code(self):
        """We do not know yet which shape HR will fill these in as. A bare
        name is a usable answer; inventing a code from it would not be."""
        self.assertEqual(hrms._person({'HOD': 'Pankaj Tripathi'}), ('', ''))
        self.assertEqual(hrms._person({'HOD': 'Pankaj Tripathi'}, 'HOD'), ('', 'Pankaj Tripathi'))

    def test_unmapped_is_empty_rather_than_a_stray_bracket(self):
        self.assertEqual(hrms._person({'HOD': ''}, 'HOD'), ('', ''))
        self.assertEqual(hrms._person({}, 'HOD'), ('', ''))

    def test_they_are_written_to_the_record(self):
        log = HrmsSyncLog.objects.create(triggered_by='test')
        hrms._write_employees(log, [{
            'Code': 'HO0999', 'Email': 'x@apisindia.com', 'FName': 'Someone',
            'EmpStatus': 'Live',
            'HOD': '(HO0235)Pankaj Tripathi',
            'LEAVERE': '(HO0101)Hemant Tripathi',
            'LEAVEAPP': '(SL0007)Arun Mishra',
        }], deactivate_missing=False, modified_since=None, emp_status=hrms.ACTIVE_ONLY)
        u = PortalUser.objects.get(employee_code='HO0999')
        self.assertEqual((u.hod_code, u.hod_name), ('HO0235', 'Pankaj Tripathi'))
        self.assertEqual((u.leave_recommender_code, u.leave_recommender_name),
                         ('HO0101', 'Hemant Tripathi'))
        self.assertEqual((u.leave_approver_code, u.leave_approver_name),
                         ('SL0007', 'Arun Mishra'))

    def test_a_profile_shows_the_name_even_when_that_person_has_no_login(self):
        """53 people have no email and so no portal account. Resolving the
        HOD by lookup alone would show nothing for someone whose HOD is
        perfectly well known -- so the name HRMS sent is preferred."""
        me = PortalUser.objects.create(employee_code='HO0998', email='me@apisindia.com',
                                       name='Me', hod_code='NA0001', hod_name='Kunal Parewa')
        r = self.client.get('/api/accounts/portal/profile/',
                            HTTP_AUTHORIZATION=f'Bearer {PortalSession.start(me)}')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['profile']['hod'], 'Kunal Parewa')


class EveryToolIsSomethingAnAdministratorCanGrant(TestCase):
    """A tool that is not in AppKey has no column in "Who can open what".

    TalentMatch arrived open to everyone signed in, on the reasoning that it
    reads files in the browser and calls no API, so there is nothing for the
    server to refuse. That is true about the data and beside the point about
    access: it compares resumes against a job description, which is P&C's
    work, and 717 people do not need it on their dashboard. The key is what
    puts the column in the matrix.
    """

    def test_talentmatch_can_be_granted_like_every_other_tool(self):
        from accounts.models import AppKey
        self.assertIn('talent-match', AppKey.values)
        self.assertEqual(AppKey.TALENT_MATCH.label, 'TalentMatch')

    def test_nobody_holds_it_until_somebody_grants_it(self):
        from accounts.models import DEFAULT_APPS
        self.assertNotIn('talent-match', DEFAULT_APPS,
                         'a recruiting tool is not a default for every new joiner')


class AdminLoginStatsTests(TestCase):
    """The Sign-ins tool: a superadmin, or someone granted it; IST days,
    each person counted once a day however often they sign in."""

    URL = '/api/accounts/portal/sign-ins/'

    def setUp(self):
        self.admin = PortalUser.objects.create(
            email=SUPERADMIN_BOOTSTRAP_EMAIL, employee_code='APIS-ADMIN',
            name='Anshul Antil', is_superadmin=True)
        self.auth = {'HTTP_AUTHORIZATION': f'Bearer {PortalSession.start(self.admin)}'}
        self.a = PortalUser.objects.create(email='a@apisindia.com', employee_code='A1', name='Aa')
        self.b = PortalUser.objects.create(email='b@apisindia.com', employee_code='B1', name='Bb')

    def test_refuses_anyone_not_granted_it(self):
        self.assertEqual(self.client.get(self.URL).status_code, 401)
        plain = {'HTTP_AUTHORIZATION': f'Bearer {PortalSession.start(self.a)}'}
        self.assertEqual(self.client.get(self.URL, **plain).status_code, 403)

    def test_someone_granted_sign_ins_can_open_it(self):
        from .models import AppKey
        self.b.app_access = [AppKey.HOME, AppKey.SIGN_INS]
        self.b.save()
        granted = {'HTTP_AUTHORIZATION': f'Bearer {PortalSession.start(self.b)}'}
        self.assertEqual(self.client.get(self.URL, **granted).status_code, 200)

    def test_counts_people_once_and_every_sign_in(self):
        PortalSession.start(self.a); PortalSession.start(self.a)        # A twice today
        PortalSession.start(self.b)
        PortalSession.objects.filter(user=self.b).update(              # B only yesterday
            created_at=timezone.now() - timedelta(days=1))
        d = self.client.get(self.URL, {'days': 7}, **self.auth).json()
        s = d['summary']
        # Today: the admin's own sign-in in setUp and A's two -> 2 people, 3 sign-ins.
        self.assertEqual((s['today_people'], s['today_logins']), (2, 3))
        self.assertEqual(s['week_people'], 3)
        self.assertEqual(s['ever_people'], 3)
        self.assertEqual(len(d['daily']), 7)
        self.assertEqual(d['daily'][0]['people'], 2)
        self.assertEqual(d['daily'][1], {'date': (timezone.localdate() - timedelta(days=1)).isoformat(),
                                         'people': 1, 'logins': 1})
        names = {p['name']: p['logins'] for p in d['day']['people']}
        self.assertEqual(names, {'Anshul Antil': 1, 'Aa': 2})

    def test_the_30_day_figure_does_not_shrink_when_the_chart_shows_7(self):
        """The cards beside the chart answer their own question.

        Asking for a 7-day chart must not quietly turn "last 30 days" into
        "last 7": they sit next to each other and would disagree.
        """
        PortalSession.start(self.a)
        PortalSession.objects.filter(user=self.a).update(
            created_at=timezone.now() - timedelta(days=20))
        for days in (7, 30, 90):
            d = self.client.get(self.URL, {'days': days}, **self.auth).json()
            self.assertEqual(d['summary']['month_people'], 2,
                             f'A signed in 20 days ago; days={days} must still see them')

    def test_it_never_asks_the_DATABASE_to_convert_time_zones(self):
        """Days are worked out in Python, on purpose.

        TruncDate(tzinfo=...) compiles to CONVERT_TZ on MySQL, which returns
        NULL -- not an error -- where the zone tables were never loaded with
        mysql_tzinfo_to_sql. A NULL matches no filter, so every day-based
        figure silently reads 0 while "ever signed in" still reads correctly:
        exactly what the live portal showed. SQLite has no such gap, so the
        only way to test it from here is to insist the SQL does no zone
        conversion at all.
        """
        from django.test.utils import CaptureQueriesContext
        from django.db import connection
        with CaptureQueriesContext(connection) as q:
            self.assertEqual(self.client.get(self.URL, **self.auth).status_code, 200)
        converts = [x['sql'] for x in q.captured_queries
                    if 'CONVERT_TZ' in x['sql'] or 'django_datetime_cast_date' in x['sql']]
        self.assertEqual(converts, [], 'the database must not be asked to convert zones')
