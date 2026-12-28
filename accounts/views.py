"""The portal's front door, and the console behind it.

Sign-in is email + a one-time code. There is no password anywhere in this
system: the company already trusts its mailboxes, and a password is one more
thing to leak, reset and re-use badly.

Everything below is deliberately explicit about failure. A door that says
"something went wrong" teaches people to file a ticket; a door that says
"that code has expired, ask for a new one" teaches them to press the button.
"""
import calendar
from datetime import date, timedelta

from django.conf import settings
from django.core.mail import send_mail
from django.utils import timezone
from rest_framework.response import Response
from rest_framework.views import APIView

from config.tz import IST, ist_day_start, local_str
from .models import (AppKey, DEFAULT_APPS, IMPLIED_APPS, SUPERADMIN_BOOTSTRAP_EMAIL,
                     HrmsSyncLog, PortalOTP, PortalSession, PortalUser, Wish)
from . import wishes
from .services import hrms, stock


# How many directory rows one admin request will return. High enough to hold
# the whole company - APIS has ~740 employed people and the HRMS sync brings
# in everyone with an email - because a directory that silently stops at N is
# a directory where the people past N cannot be granted anything, and nobody
# can see that happening. Kept as a real limit anyway so a runaway table can
# never try to serialise itself into one response.
ADMIN_LIST_CAP = 5000


# ── helpers ──────────────────────────────────────────────────────────────────
def _mask_email(email):
    """a****l@apisindia.com - enough to recognise your own address, not someone else's."""
    try:
        local, domain = email.split('@', 1)
    except ValueError:
        return email
    if len(local) <= 2:
        return f'{local[0]}***@{domain}'
    return f'{local[0]}{"*" * (len(local) - 2)}{local[-1]}@{domain}'


def _client_ip(request):
    fwd = request.META.get('HTTP_X_FORWARDED_FOR', '')
    return (fwd.split(',')[0].strip() if fwd else request.META.get('REMOTE_ADDR', '')) or ''


def serialize_user(u):
    return {
        'id': u.id,
        'employee_code': u.employee_code,
        'email': u.email or '',
        'can_sign_in': u.can_sign_in,
        'name': u.name,
        'designation': u.designation,
        'department': u.department,
        'location': u.location,
        'reporting_manager_code': u.reporting_manager_code,
        'reporting_manager_name': u.reporting_manager_name,
        'hod_code': u.hod_code,
        'hod_name': u.hod_name,
        'leave_recommender_code': u.leave_recommender_code,
        'leave_recommender_name': u.leave_recommender_name,
        'leave_approver_code': u.leave_approver_code,
        'leave_approver_name': u.leave_approver_name,
        'is_active': u.is_active,
        'is_superadmin': u.is_superadmin,
        'is_bootstrap': u.is_bootstrap_superadmin,
        'can_edit_tree': u.can_edit_tree,
        'can_manage_tree': u.can_manage_tree,
        'can_view_confidential_vacancies': u.can_view_confidential_vacancies,
        'can_review_referrals': u.can_review_referrals,
        'allowed_apps': u.allowed_apps,
        'from_hrms': u.from_hrms,
        'last_login_at': local_str(u.last_login_at, '%d-%m-%Y %H:%M'),
        'last_synced_at': local_str(u.last_synced_at, '%d-%m-%Y %H:%M'),
    }


# Moved to accounts.auth so the other apps can ask "who is this?" without
# importing a views module. Re-exported here because this name is used
# throughout the file and by callers that already import it from views.
from .auth import current_session, require_user  # noqa: E402,F401


def _bootstrap_superadmin():
    """Make sure the founding account exists and is a superadmin.

    Called on every sign-in attempt for that address so the portal is usable
    on a completely empty database - before Pocket HRMS has ever been synced.
    """
    u, created = PortalUser.objects.get_or_create(
        email=SUPERADMIN_BOOTSTRAP_EMAIL,
        defaults={'employee_code': 'APIS-ADMIN', 'name': 'Anshul Antil',
                  'designation': 'Administrator', 'department': 'IT',
                  'app_access': [c.value for c in AppKey]})
    if not (u.is_superadmin and u.is_active):
        u.is_superadmin = True
        u.is_active = True
        u.save(update_fields=['is_superadmin', 'is_active'])
    return u


def _dev_login():
    """True only on a developer's machine, and only if they opted in.

    Read through getattr so an older .env or a settings module without the
    flag simply means 'off' rather than an AttributeError at sign-in.
    """
    return bool(getattr(settings, 'PORTAL_DEV_LOGIN', False))


class PortalAPIView(APIView):
    """Base for every portal endpoint.

    Opts out of DRF's project-wide JWTAuthentication. These views carry their
    own opaque session tokens in the same Authorization header, and SimpleJWT
    would try to parse one as a JWT, fail, and answer 401 before any code here
    ran — so a perfectly good session looked like a rejected one.
    """
    authentication_classes = []
    permission_classes = []


# ── sign-in ──────────────────────────────────────────────────────────────────
class RequestOTPView(PortalAPIView):
    """Step one: prove you own a company mailbox."""

    def post(self, request):
        email = (request.data.get('email') or '').strip().lower()
        if not email or '@' not in email:
            return Response({'error': 'Enter your work email address.'}, status=400)

        if email == SUPERADMIN_BOOTSTRAP_EMAIL.lower():
            user = _bootstrap_superadmin()
        else:
            user = PortalUser.objects.filter(email__iexact=email, is_active=True).first()

        # On a developer's machine there is no HRMS sync, so the directory is
        # empty and nobody but the bootstrap account can get in. Register a
        # company address on first use so the whole team can run the app
        # locally. Off unless PORTAL_DEV_LOGIN=1 is in their own .env.
        #
        # Note the second condition. The lookup above filters on is_active, so
        # a DISABLED person also comes back as None — creating then would both
        # break on the unique email and, but for that constraint, hand a
        # switched-off account a way back in. Someone who has been disabled
        # must stay disabled, on a developer's machine as much as anywhere.
        if (user is None and _dev_login() and email.endswith('@apisindia.com')
                and not PortalUser.objects.filter(email__iexact=email).exists()):
            user = PortalUser.objects.create(
                email=email, name=email.split('@')[0].replace('.', ' ').title(),
                employee_code=f'DEV-{email.split("@")[0][:12]}',
                designation='Developer', department='IT',
                app_access=[c.value for c in AppKey])

        # A wrong address and an unknown address answer identically. This
        # endpoint is reachable from the internet, and answering "no such
        # person" turns it into a directory of who works here.
        generic = Response({'message': f'If {email} is registered, a sign-in code is on its way.',
                            'masked_email': _mask_email(email)})
        if not user:
            return generic

        # Rate limit per account, so a stolen address cannot be used to flood
        # someone's inbox or to grind through codes by asking for new ones.
        recent = PortalOTP.objects.filter(
            user=user, created_at__gte=timezone.now() - PortalOTP.RESEND_WINDOW).count()
        if recent >= PortalOTP.MAX_PER_WINDOW:
            return Response({'error': 'Too many codes requested. Please wait a few minutes '
                                      'and try again.'}, status=429)

        code = PortalOTP.issue(user)

        # Locally there are no SMTP credentials, so emailing the code would
        # fail and lock the developer out of their own build. Hand it back in
        # the response instead — the login screen fills it in. This is the one
        # place a code is ever exposed, and it cannot happen on a server:
        # PORTAL_DEV_LOGIN is absent from every deployed .env.
        if _dev_login():
            print(f'[portal] dev sign-in code for {email}: {code}')
            return Response({**generic.data, 'dev_otp': code})

        try:
            send_mail(
                subject='Your APIS Intranet sign-in code',
                message=(f'Hi {user.name.split()[0] if user.name else "there"},\n\n'
                         f'Your sign-in code for the APIS Intranet is:\n\n    {code}\n\n'
                         f'It is valid for 5 minutes and can be used once.\n'
                         f'If you did not ask to sign in, you can ignore this email — '
                         f'nobody can get in without this code.\n\n'
                         f'— APIS Intranet'),
                from_email=settings.DEFAULT_FROM_EMAIL,
                recipient_list=[user.email], fail_silently=False)
        except Exception as e:
            return Response({'error': f'Could not send the code: {e}'}, status=500)
        return generic


class VerifyOTPView(PortalAPIView):
    """Step two: the code, in exchange for a session."""

    def post(self, request):
        email = (request.data.get('email') or '').strip().lower()
        code = (request.data.get('otp') or '').strip()
        if not email or not code:
            return Response({'error': 'Enter the 6-digit code we emailed you.'}, status=400)

        user = PortalUser.objects.filter(email__iexact=email, is_active=True).first()
        if not user:
            return Response({'error': 'That code is not valid. Please request a new one.'}, status=400)

        otp = PortalOTP.objects.filter(user=user, is_used=False).order_by('-created_at').first()
        if not otp:
            return Response({'error': 'No sign-in code outstanding. Please request one.'}, status=400)
        if otp.expires_at <= timezone.now():
            return Response({'error': 'That code has expired. Please request a new one.'}, status=400)
        if otp.attempts >= PortalOTP.MAX_ATTEMPTS:
            return Response({'error': 'Too many incorrect attempts. Please request a new code.'},
                            status=429)

        if not otp.matches(code):
            left = max(0, PortalOTP.MAX_ATTEMPTS - otp.attempts)
            if left == 0:
                otp.is_used = True
                otp.save(update_fields=['is_used'])
                return Response({'error': 'Too many incorrect attempts. Please request a new code.'},
                                status=429)
            return Response({'error': f'That code is not right. {left} attempt'
                                      f'{"" if left == 1 else "s"} left.'}, status=400)

        otp.is_used = True
        otp.save(update_fields=['is_used'])
        token = PortalSession.start(user, request.META.get('HTTP_USER_AGENT', ''), _client_ip(request))
        user.last_login_at = timezone.now()
        user.save(update_fields=['last_login_at'])
        return Response({'message': 'Signed in.', 'token': token, 'user': serialize_user(user)})


def is_new_joiner(u):
    """On the home page's New Joiners list: joined within its window."""
    if not (u.is_active and u.date_of_joining):
        return False
    today = timezone.localtime(timezone.now(), IST).date()
    return today - timedelta(days=CelebrationsView.JOINED_DAYS) <= u.date_of_joining <= today


class MeView(PortalAPIView):
    """Who am I, and what may I open? The SPA's gate on every load.

    `welcome` is true for a new joiner who has not yet seen the "Welcome
    aboard" note - the page shows it and then says so (WelcomedView).
    `welcome_today` keeps it in their notifications for the rest of that day.
    """

    def get(self, request):
        s = current_session(request)
        if not s:
            return Response({'error': 'Not signed in.'}, status=401)
        s.touch()
        u = s.user
        today = timezone.localtime(timezone.now(), IST).date()
        return Response({'user': {
            **serialize_user(u),
            'welcome': u.welcomed_at is None and is_new_joiner(u),
            # Shown today: it stays in their notifications until midnight.
            'welcome_today': bool(u.welcomed_at)
                             and timezone.localtime(u.welcomed_at, IST).date() == today,
        }})


class WelcomedView(PortalAPIView):
    """The welcome note has been shown: never show it to this person again."""

    def post(self, request):
        s = current_session(request)
        if not s:
            return Response({'error': 'Not signed in.'}, status=401)
        PortalUser.objects.filter(pk=s.user.pk, welcomed_at=None).update(welcomed_at=timezone.now())
        return Response({'ok': True})


class MyProfileView(PortalAPIView):
    """Everything the company records about the person asking -- and only
    about them.

    The HRMS feed carries far more than the portal was keeping, and the
    natural place for the useful part of it is the one screen where showing
    it raises no question at all: your own. Nobody can read anybody else's
    through here; the session decides whose row is returned, and there is no
    parameter that could say otherwise.

    Deliberately left out:

    - the birth YEAR. Day and month are what a birthday needs, and the model
      says so already -- see PortalUser.date_of_birth.
    - the grade code ("O2", "M3"). It is theirs, so this is a judgement not a
      rule, but a bare cadre letter with no explanation beside it reads as a
      ranking and starts conversations HR has to finish. Say the word and it
      goes in.
    - anything from the wider record: PAN, Aadhaar, bank, PF and ESI numbers
      are in the upstream feed and are no business of an intranet.
    """

    def get(self, request):
        s = current_session(request)
        if not s:
            return Response({'error': 'Not signed in.'}, status=401)
        s.touch()
        u = s.user

        served = None
        if u.date_of_joining:
            today, start = timezone.localdate(), u.date_of_joining
            months = (today.year - start.year) * 12 + today.month - start.month
            if today.day < start.day:        # the month is not complete yet
                months -= 1
            months = max(months, 0)
            years, rest = divmod(months, 12)
            served = ', '.join(
                part for part in (
                    f'{years} year{"s" if years != 1 else ""}' if years else '',
                    f'{rest} month{"s" if rest != 1 else ""}' if rest else '',
                ) if part) or 'Joined this month'

        # The four people on somebody's record: who they report to, their
        # head of department, and who recommends and approves their leave.
        # Mostly empty on this tenant today, so each resolves to nothing
        # rather than showing a code nobody recognises -- and each starts
        # working by itself the day HR fills it in.
        #
        # The name HRMS sent is preferred over a lookup, because the person
        # named may not have a portal account at all (53 of them have no
        # email and so no login); falling straight to the lookup would show
        # an empty HOD for someone whose HOD is perfectly well known.
        def who(code, name):
            if name:
                return name
            if not code:
                return ''
            return (PortalUser.objects.filter(employee_code=code)
                    .values_list('name', flat=True).first() or '')

        manager = who(u.reporting_manager_code, u.reporting_manager_name)

        return Response({'profile': {
            'name': u.name,
            'employee_code': u.employee_code,
            'email': u.email or '',
            'designation': u.designation,
            'department': u.department,
            'category': u.category,
            'location': u.location,
            'office_mobile': u.office_mobile,
            'manager': manager,
            'hod': who(u.hod_code, u.hod_name),
            'leave_recommender': who(u.leave_recommender_code, u.leave_recommender_name),
            'leave_approver': who(u.leave_approver_code, u.leave_approver_name),
            'date_of_joining': (u.date_of_joining.strftime('%d %b %Y')
                                if u.date_of_joining else ''),
            'served': served,
            # In full here. The rule about never rendering the birth year is
            # about the celebrations feed, which shows everybody's birthday to
            # everybody; your own record is a different question, and a date
            # missing its year reads as broken.
            'birthday': u.date_of_birth.strftime('%d %b %Y') if u.date_of_birth else '',
            'is_superadmin': u.is_superadmin,
            'from_hrms': u.from_hrms,
            'last_synced_at': local_str(u.last_synced_at, '%d-%m-%Y %H:%M'),
        }})


class LogoutView(PortalAPIView):
    def post(self, request):
        s = current_session(request)
        if s:
            s.revoked_at = timezone.now()
            s.save(update_fields=['revoked_at'])
        # Signing out something already signed out is a success, not an error.
        return Response({'message': 'Signed out.'})


# ── console (superadmin only) ────────────────────────────────────────────────
class _AdminView(PortalAPIView):
    """Shared gate: everything below is superadmin-only."""

    def _guard(self, request):
        s = current_session(request)
        if not s:
            return None, Response({'error': 'Not signed in.'}, status=401)
        if not s.user.is_superadmin:
            return None, Response({'error': 'This console is for administrators.'}, status=403)
        return s, None


class AdminUsersView(_AdminView):
    """The directory, and the access controls over it."""

    def get(self, request):
        s, err = self._guard(request)
        if err:
            return err
        q = (request.query_params.get('q') or '').strip()
        rows = PortalUser.objects.all()
        if q:
            from django.db.models import Q
            rows = rows.filter(Q(name__icontains=q) | Q(email__icontains=q)
                               | Q(employee_code__icontains=q) | Q(department__icontains=q))

        matched = rows.count()
        users = [serialize_user(u) for u in rows[:ADMIN_LIST_CAP]]

        # Counted here, over every ACTIVE user, rather than in the browser over
        # the page that happened to be sent. An HRMS sync took this past the
        # old 500-row cap, and "2 of 500" was being read as the whole company
        # when it was really the truncated list talking about itself.
        #
        # Disabled people are excluded because the card answers "who can open
        # this" - and somebody who cannot sign in cannot open anything, whatever
        # their app_access still says. Counting them made every tool look more
        # widely available than it is.
        per_app = {c.value: 0 for c in AppKey}
        for access, is_super in (PortalUser.objects.filter(is_active=True)
                                 .values_list('app_access', 'is_superadmin')):
            held = set(access or [])
            for a in list(held):
                held.update(IMPLIED_APPS.get(a, ()))   # full NPD access opens the tracker too
            for key in per_app:
                if is_super or key in held:
                    per_app[key] += 1

        return Response({
            'users': users,
            'total': PortalUser.objects.count(),
            'matched': matched,          # how many the search found
            'returned': len(users),      # how many were actually sent
            'truncated': matched > len(users),
            'active': PortalUser.objects.filter(is_active=True).count(),
            'superadmins': PortalUser.objects.filter(is_superadmin=True).count(),
            'apps': [{'key': c.value, 'label': c.label,
                      'can_open': per_app.get(c.value, 0)} for c in AppKey],
            'hrms_configured': hrms.is_configured(),
        })

    def post(self, request):
        """Create a person the HRMS does not know about yet (contractor, new joiner)."""
        s, err = self._guard(request)
        if err:
            return err
        email = (request.data.get('email') or '').strip().lower()
        name = (request.data.get('name') or '').strip()
        code = (request.data.get('employee_code') or '').strip()
        if not email or '@' not in email or not name or not code:
            return Response({'error': 'Employee code, name and email are all needed.'}, status=400)
        if PortalUser.objects.filter(email__iexact=email).exists():
            return Response({'error': 'Someone already has that email.'}, status=400)
        if PortalUser.objects.filter(employee_code=code).exists():
            return Response({'error': 'That employee code is already in use.'}, status=400)
        u = PortalUser.objects.create(
            employee_code=code, email=email, name=name,
            designation=(request.data.get('designation') or '').strip(),
            department=(request.data.get('department') or '').strip(),
            location=(request.data.get('location') or '').strip(),
            # An empty list means "grant nothing", which is a deliberate choice;
            # `or DEFAULT_APPS` read it as "not specified" and quietly handed the
            # person three tools the administrator had just unticked.
            app_access=(list(request.data['app_access'])
                        if isinstance(request.data.get('app_access'), list)
                        else list(DEFAULT_APPS)))
        return Response({'message': f'{u.name} can now sign in.', 'user': serialize_user(u)})


class AdminUserDetailView(_AdminView):
    """Inspect and change one person."""

    def get(self, request, user_id):
        """Everything the portal holds on this person, including what Pocket
        HRMS sent verbatim - so a wrong department or a missing email can be
        traced to upstream rather than guessed at."""
        s, err = self._guard(request)
        if err:
            return err
        u = PortalUser.objects.filter(id=user_id).first()
        if not u:
            return Response({'error': 'No such user.'}, status=404)
        return Response({
            'user': serialize_user(u),
            'hrms_raw': u.hrms_raw or {},
            'hrms_fields_requested': hrms.EMPLOYEE_FIELDS,
            'sessions': [{
                'id': x.id, 'ip_address': x.ip_address,
                'user_agent': x.user_agent[:120],
                'last_seen_at': local_str(x.last_seen_at, '%d-%m-%Y %H:%M'),
            } for x in u.sessions.filter(revoked_at__isnull=True,
                                         expires_at__gt=timezone.now())[:20]],
        })

    def patch(self, request, user_id):
        s, err = self._guard(request)
        if err:
            return err
        u = PortalUser.objects.filter(id=user_id).first()
        if not u:
            return Response({'error': 'No such user.'}, status=404)

        d = request.data
        # The founding account is the way back in when something goes wrong.
        # Refusing here rather than trusting the UI to hide the switch.
        if u.is_bootstrap_superadmin and (d.get('is_active') is False
                                          or d.get('is_superadmin') is False):
            return Response({'error': 'The founding administrator account cannot be '
                                      'disabled or demoted — it is the way back in.'}, status=400)
        # Nor can the last superadmin standing remove themselves.
        if d.get('is_superadmin') is False and u.is_superadmin:
            if PortalUser.objects.filter(is_superadmin=True, is_active=True).count() <= 1:
                return Response({'error': 'That is the last administrator. Promote someone '
                                          'else first.'}, status=400)

        if 'is_active' in d:
            u.is_active = bool(d['is_active'])
        if 'is_superadmin' in d:
            u.is_superadmin = bool(d['is_superadmin'])
        if 'can_edit_tree' in d:
            u.can_edit_tree = bool(d['can_edit_tree'])
        if 'can_manage_tree' in d:
            # Adding and removing people from the org chart. Granted on its
            # own, it carries editing with it (see auth.require_tree_editor),
            # so revoking the edit grant does not take it away -- the console
            # shows them as two separate switches for that reason.
            u.can_manage_tree = bool(d['can_manage_tree'])
        if 'can_view_confidential_vacancies' in d:
            u.can_view_confidential_vacancies = bool(d['can_view_confidential_vacancies'])
        if 'can_review_referrals' in d:
            u.can_review_referrals = bool(d['can_review_referrals'])
        if 'app_access' in d:
            wanted = d['app_access'] or []
            unknown = [a for a in wanted if a not in AppKey.values]
            if unknown:
                return Response({'error': f'Unknown app(s): {", ".join(unknown)}'}, status=400)
            u.app_access = list(wanted)
        # Email is the sign-in identity, so it is editable but guarded: a typo in
        # an address locks that person out with no clue why, and a duplicate
        # would make two people answer to one sign-in.
        if 'email' in d:
            email = (d['email'] or '').strip().lower()
            if not email or '@' not in email:
                return Response({'error': 'That is not an email address.'}, status=400)
            if u.is_bootstrap_superadmin and email != SUPERADMIN_BOOTSTRAP_EMAIL.lower():
                return Response({'error': 'The founding account is identified by its '
                                          'address, so that one cannot be changed.'}, status=400)
            if PortalUser.objects.filter(email__iexact=email).exclude(id=u.id).exists():
                return Response({'error': 'Someone else already has that address.'}, status=400)
            u.email = email

        if 'employee_code' in d:
            code = (d['employee_code'] or '').strip()
            if not code:
                return Response({'error': 'An employee code is required.'}, status=400)
            if PortalUser.objects.filter(employee_code__iexact=code).exclude(id=u.id).exists():
                return Response({'error': 'That employee code is already in use.'}, status=400)
            u.employee_code = code

        for f in ('name', 'designation', 'department', 'location',
                  'reporting_manager_code'):
            if f in d:
                setattr(u, f, (d[f] or '').strip())
        u.save()

        # Access taken away should mean access taken away now, not in 12 hours.
        if not u.is_active:
            u.sessions.filter(revoked_at__isnull=True).update(revoked_at=timezone.now())
        return Response({'message': f'{u.name} updated.', 'user': serialize_user(u)})


    def delete(self, request, user_id):
        """Remove someone from the portal for good.

        Distinct from disabling, which is the right answer for a leaver: it
        keeps the record and can be undone. This is for a row that should never
        have existed - a duplicate, a test account, a typo'd import - so it
        takes the person's own name as confirmation rather than a yes/no.

        Anyone synced from Pocket HRMS comes straight back on the next sync, so
        the response says so rather than letting an admin think it stuck.
        """
        s, err = self._guard(request)
        if err:
            return err
        u = PortalUser.objects.filter(id=user_id).first()
        if not u:
            return Response({'error': 'No such user.'}, status=404)

        if u.is_bootstrap_superadmin:
            return Response({'error': 'The founding administrator cannot be removed — '
                                      'it is the way back in.'}, status=400)
        if u.is_superadmin and PortalUser.objects.filter(
                is_superadmin=True, is_active=True).count() <= 1:
            return Response({'error': 'That is the last administrator. Promote someone '
                                      'else first.'}, status=400)
        if (request.data.get('confirm_name') or '').strip().lower() != u.name.strip().lower():
            return Response({'error': f'Type "{u.name}" to confirm the removal.'}, status=400)

        name, from_hrms = u.name, u.from_hrms
        u.delete()
        return Response({
            'message': f'{name} removed.',
            'warning': ('This person came from Pocket HRMS and will reappear on the next '
                        'sync. Disable them instead if you want them to stay out.')
            if from_hrms else '',
        })


class AdminBulkAccessView(_AdminView):
    """Grant or revoke one tool across many people at once.

    Opening thirty drawers to give thirty people the same tool is how an
    administrator ends up not bothering, and everyone gets left with whatever
    the default was.
    """

    def post(self, request):
        s, err = self._guard(request)
        if err:
            return err

        ids = request.data.get('user_ids') or []
        action = str(request.data.get('action') or '')
        app = str(request.data.get('app') or '')

        if not ids:
            return Response({'error': 'Choose some people first.'}, status=400)
        if action not in ('grant', 'revoke', 'enable', 'disable'):
            return Response({'error': 'Unknown action.'}, status=400)
        if action in ('grant', 'revoke') and app not in AppKey.values:
            return Response({'error': f'Unknown tool "{app}".'}, status=400)

        people = PortalUser.objects.filter(id__in=ids)
        # Active superadmins outside this batch survive the operation no matter
        # what. If there are none, at least one superadmin inside the batch has
        # to be kept active, the same protection the one-by-one disable gives.
        outside_survivors = PortalUser.objects.filter(
            is_superadmin=True, is_active=True).exclude(id__in=ids).count()
        changed, skipped = 0, []

        for u in people:
            if action == 'disable':
                if u.is_bootstrap_superadmin:
                    skipped.append(f'{u.name} (founding account)')
                    continue
                if u.is_superadmin and u.is_active and outside_survivors < 1:
                    skipped.append(f'{u.name} (last administrator)')
                    outside_survivors += 1   # this one is now the protected survivor
                    continue
                u.is_active = False
                u.sessions.filter(revoked_at__isnull=True).update(revoked_at=timezone.now())
            elif action == 'enable':
                u.is_active = True
            else:
                access = list(u.app_access or [])
                if action == 'grant' and app not in access:
                    access.append(app)
                elif action == 'revoke' and app in access:
                    access.remove(app)
                else:
                    continue        # already in the state asked for
                u.app_access = access
            u.save()
            changed += 1

        return Response({'changed': changed, 'skipped': skipped,
                         'message': f'{changed} '
                                    f'{"person" if changed == 1 else "people"} updated.'})


class AdminSyncView(_AdminView):
    """Pull the employee master from Pocket HRMS."""

    def get(self, request):
        s, err = self._guard(request)
        if err:
            return err
        return Response({
            'configured': hrms.is_configured(),
            'base_url': getattr(settings, 'POCKET_HRMS_BASE_URL', ''),
            'logs': [{
                'id': l.id, 'ok': l.ok,
                'started_at': local_str(l.started_at, '%d-%m-%Y %H:%M'),
                'triggered_by': l.triggered_by, 'fetched': l.fetched,
                'created': l.created, 'updated': l.updated,
                'deactivated': l.deactivated, 'skipped_no_email': l.skipped_no_email,
                'skipped_leavers': l.skipped_leavers,
                'skipped_duplicate_email': l.skipped_duplicate_email,
                'skipped_bad_row': l.skipped_bad_row,
                'message': l.message,
            } for l in HrmsSyncLog.objects.all()[:25]],
        })

    def post(self, request):
        s, err = self._guard(request)
        if err:
            return err
        if not hrms.is_configured():
            return Response({'error': 'No Pocket HRMS token configured yet. Set '
                                      'POCKET_HRMS_TOKEN on the server first.'}, status=400)
        days = request.data.get('modified_since_days')
        since = None
        if days:
            try:
                since = (timezone.now() - timedelta(days=int(days))).date()
            except (TypeError, ValueError):
                return Response({'error': 'modified_since_days must be a number.'}, status=400)
        try:
            log = hrms.sync_employees(triggered_by=s.user.email, modified_since=since)
        except hrms.HrmsError as e:
            return Response({'error': str(e)}, status=502)
        return Response({'message': log.message, 'log': {
            'ok': log.ok, 'fetched': log.fetched, 'created': log.created,
            'updated': log.updated, 'deactivated': log.deactivated,
            'skipped_no_email': log.skipped_no_email,
            'skipped_leavers': log.skipped_leavers,
            'skipped_duplicate_email': log.skipped_duplicate_email,
            'skipped_bad_row': log.skipped_bad_row,
        }})


class AdminHrmsPreviewView(_AdminView):
    """A live peek at the raw employee master, straight from Pocket HRMS.

    Deliberately separate from a sync: this writes nothing. It is how an
    administrator answers "what is upstream actually sending?" - including
    which columns exist at all, which is the only reliable way to tell whether
    a field the portal wants is available on this tenant.
    """

    def get(self, request):
        s, err = self._guard(request)
        if err:
            return err
        if not hrms.is_configured():
            return Response({'error': 'No Pocket HRMS token configured yet. Set '
                                      'POCKET_HRMS_TOKEN on the server first.',
                             'configured': False}, status=400)
        try:
            limit = min(int(request.query_params.get('limit') or 5), 25)
        except (TypeError, ValueError):
            limit = 5

        # ?discover=1 leaves the EmployeeFields header off entirely, which is
        # Pocket HRMS support's own recommended way to find this tenant's real
        # configured column names rather than guess at EmailId vs Email.
        discover = request.query_params.get('discover') in ('1', 'true', 'True')
        try:
            if discover:
                columns, rows = hrms.discover_fields(sample_size=limit)
            else:
                rows = hrms.fetch_page(take=limit, offset=0, emp_status='ALL')
                # The union of keys across the sample, so a column absent from
                # the first record is still reported rather than silently missed.
                columns = sorted({k for r in rows if isinstance(r, dict) for k in r})
        except hrms.HrmsError as e:
            return Response({'error': str(e), 'configured': True}, status=502)

        return Response({
            'configured': True,
            'discovered': discover,
            'requested_fields': hrms.EMPLOYEE_FIELDS if not discover else None,
            'returned_columns': columns,
            'sample': rows,
            'count': len(rows),
        })


class CelebrationsView(PortalAPIView):
    """Birthdays, work anniversaries and new joiners, for the home dashboard.

    Only people who currently work here. A leaver's birthday appearing on the
    intranet is the kind of mistake nobody forgets, so is_active does the
    filtering here rather than the caller being trusted to remember.

    Deliberately NOT an admin endpoint - this is the one bit of directory data
    every employee is meant to see about their colleagues.
    """

    # The small cards show the week ahead - "whose birthday do I need to know
    # about", which is a this-week question. At ~660 employees a month's worth
    # is fifty-odd names, which is a list nobody reads, not a card.
    WINDOW_DAYS = 7           # how far ahead birthdays and anniversaries look
    # How far back "new joiner" reaches. It was a week, to match the
    # birthday window beside it, and on a company of ~700 a week is empty
    # most weeks -- the card read as broken rather than quiet. Confirmed
    # 14-10-2026: 19 people joined in the previous month and the card had
    # been blank since the 6th, correctly and uselessly. A month is the
    # span over which "who is new" is still worth knowing.
    JOINED_DAYS = 30
    LIMIT = 12

    # ?scope=all, behind "View all", is THIS CALENDAR MONTH: today to the end
    # of the month for what is coming, the 1st to today for who has arrived.
    # Not a rolling window and not the whole year - "who else this month" is
    # the question the button is actually asking.
    ALL_LIMIT = 2000

    def get(self, request):
        s = current_session(request)
        if not s:
            return Response({'error': 'Sign in to see this.'}, status=401)

        everyone = request.query_params.get('scope') == 'all'
        limit = self.ALL_LIMIT if everyone else self.LIMIT

        # Read through accounts.wishes so the card and the wish endpoints
        # cannot disagree about what day it is, for the same reason they share
        # next_occurrence below.
        today = wishes.today_ist()
        people = PortalUser.objects.filter(is_active=True)

        # "View all" runs to the end of this month; the cards run a week out.
        # The card window still crosses the month boundary, because on the 29th
        # "the next 7 days" genuinely includes the 3rd - it is only the full
        # list that is deliberately cut at the month end.
        month_end = date(today.year, today.month,
                         calendar.monthrange(today.year, today.month)[1])
        window = (month_end - today).days if everyone else self.WINDOW_DAYS

        def upcoming(rows, field):
            """Sorted by how many days until the next occurrence.

            The date maths lives in accounts.wishes.next_occurrence, shared
            with the wish endpoints on purpose: a wish is addressed to the day
            it is for, so if this card and that module disagreed by one day,
            every wish sent from here would land on a day the recipient is not
            celebrating and nobody would find out until a birthday.
            """
            out = []
            for u in rows:
                d = getattr(u, field)
                nxt = wishes.next_occurrence(d, today)
                if not nxt:
                    continue
                delta = (nxt - today).days
                if delta <= window:
                    out.append((delta, nxt, u, d))
            out.sort(key=lambda x: (x[0], x[2].name))
            return out[:limit]

        # Which of these people this person has already wished, so each row can
        # say "Wished" rather than offering the button again.
        already = wishes.wished_by(s.user, today)

        def shown(u):
            return {
                # The directory key the wish endpoint is addressed to. The
                # employee code is deliberately NOT sent: this feed is the one
                # bit of directory data every employee sees about everyone, and
                # it has always been name, department and designation only.
                'id': u.id,
                'name': u.name, 'department': u.department,
                'designation': u.designation,
                'is_me': u.id == s.user.id,
            }

        birthdays = [{
            **shown(u),
            # Day and month only. The year is stored because anniversaries need
            # it, but a colleague's age is nobody's business on a dashboard.
            'date': nxt.strftime('%d %b').lstrip('0'),
            'days_away': delta, 'is_today': delta == 0,
            'wished': (u.id, 'birthday') in already,
        } for delta, nxt, u, _ in upcoming(people.exclude(date_of_birth=None), 'date_of_birth')]

        anniversaries = [{
            **shown(u),
            'date': nxt.strftime('%d %b').lstrip('0'),
            'days_away': delta, 'is_today': delta == 0,
            # "5 years" is the whole point of an anniversary; a first one has
            # not happened yet, so it is not one.
            'years': nxt.year - orig.year,
            'wished': (u.id, 'anniversary') in already,
        } for delta, nxt, u, orig in upcoming(
            people.exclude(date_of_joining=None), 'date_of_joining')
            if nxt.year - orig.year >= 1]

        # Recent arrivals, newest first. Everyone who ever joined is not a list
        # of new joiners - it is the staff list in date order, and under that
        # heading it reads as a bug.
        #
        # Both views use the same JOINED_DAYS window, unlike birthdays and
        # anniversaries, which run to the month end. "View all" on a calendar
        # month would have shown FEWER people than the card beside it for most
        # of any month -- on the 5th the card looks back into last month and
        # the list would have started on the 1st -- and a "View all" that
        # hides names the card is already showing is simply wrong.
        since = today - timedelta(days=self.JOINED_DAYS)
        joiners = [{
            **shown(u),
            'date': u.date_of_joining.strftime('%d %b').lstrip('0'),
            'days_ago': (today - u.date_of_joining).days,
        } for u in people.filter(date_of_joining__gte=since,
                                 date_of_joining__lte=today)
                         .order_by('-date_of_joining', 'name')[:limit]]

        return Response({
            'birthdays': birthdays,
            'anniversaries': anniversaries,
            'new_joiners': joiners,
            # So the widgets can tell "nobody this month" apart from "the feed
            # has never run", which look identical and mean opposite things.
            'has_data': people.exclude(date_of_birth=None).exists()
                        or people.exclude(date_of_joining=None).exists(),
        })


class WishesView(PortalAPIView):
    """Birthday and anniversary wishes: what has arrived for me, and sending one.

    GET answers with the wishes dated TODAY and nothing else. That is the whole
    of the expiry rule -- see accounts.wishes for why there is no cleanup job.

    Open to every signed-in employee, deliberately not gated behind an AppKey.
    Wishing a colleague a happy birthday is not a tool somebody is granted; it
    belongs with the celebrations feed beside it, which has always been open to
    everyone who works here.
    """

    def get(self, request):
        user, err = require_user(request)
        if err:
            return err
        today = wishes.today_ist()
        rows = wishes.feed_for(user, today)
        return Response({
            'wishes': rows,
            'unseen': sum(1 for w in rows if not w['seen']),
            # Empty on all but one or two days a year. The banner uses this to
            # decide whether to appear at all, so it must say "today" rather
            # than "soon".
            'my_occasions': wishes.my_occasions(user, today),
        })

    def post(self, request):
        user, err = require_user(request)
        if err:
            return err
        try:
            recipient_id = int(request.data.get('to') or 0)
        except (TypeError, ValueError):
            return Response({'error': 'Pick somebody to wish.'}, status=400)
        payload, problem = wishes.send(
            user, recipient_id,
            (request.data.get('occasion') or '').strip(),
            request.data.get('message') or '')
        if problem:
            message, status = problem
            return Response({'error': message}, status=status)
        return Response(payload, status=201)


class WishesSeenView(PortalAPIView):
    """Clears the unread dot on the bell.

    Marks today's wishes as seen; it does NOT hide them. A wish you have read
    is still yours for the rest of your birthday, and a greeting that vanishes
    the moment you glance at it is worse than no greeting.
    """

    def post(self, request):
        user, err = require_user(request)
        if err:
            return err
        n = Wish.objects.filter(recipient=user, occasion_date=wishes.today_ist(),
                                seen_at=None).update(seen_at=timezone.now())
        return Response({'marked': n})


class TickerView(PortalAPIView):
    """The APIS share price for the dashboard banner.

    Cached upstream of here, so ~660 people loading the dashboard is still one
    call to Yahoo every quarter hour rather than one per visitor.
    """

    def get(self, request):
        if not current_session(request):
            return Response({'error': 'Sign in to see this.'}, status=401)
        return Response(stock.ticker())


class AdminSessionsView(_AdminView):
    """Who is signed in, and the ability to end it."""

    def get(self, request):
        s, err = self._guard(request)
        if err:
            return err
        live = (PortalSession.objects.select_related('user')
                .filter(revoked_at__isnull=True, expires_at__gt=timezone.now()))
        return Response({'sessions': [{
            'id': x.id, 'name': x.user.name, 'email': x.user.email,
            'ip_address': x.ip_address, 'user_agent': x.user_agent[:120],
            'last_seen_at': x.last_seen_at.strftime('%d-%m-%Y %H:%M'),
            'is_you': x.id == s.id,
        } for x in live[:200]]})

    def delete(self, request, session_id=None):
        s, err = self._guard(request)
        if err:
            return err
        x = PortalSession.objects.filter(id=session_id).first()
        if not x:
            return Response({'error': 'No such session.'}, status=404)
        x.revoked_at = timezone.now()
        x.save(update_fields=['revoked_at'])
        return Response({'message': 'Session ended.'})


class AdminLoginStatsView(PortalAPIView):
    """How many people sign in to the intranet: today, this week, this month,
    and day by day. The "Sign-ins" tool: a superadmin always, anyone else
    only if granted AppKey.SIGN_INS in the Admin Console.

      GET /api/accounts/portal/sign-ins/?days=30&date=YYYY-MM-DD

    Counted from PortalSession: every successful sign-in opens exactly one
    session row, and rows are never deleted, so the history goes back to the
    first sign-in. Days are India days (IST). "People" counts each person
    once however many times they signed in; "sign-ins" counts every one.
    `date` picks the day whose list of names is returned (default today).

    Every day here is a datetime range worked out in Python, never a
    TruncDate(tzinfo=...). On MySQL that compiles to CONVERT_TZ, which
    answers NULL -- not an error -- when the server's zone tables were never
    loaded, and a NULL matches no filter: the page then reports nobody signed
    in today while still reporting the people who ever did. It did exactly
    that on the live portal.
    """

    def get(self, request):
        from .auth import require_app
        _, err = require_app(request, AppKey.SIGN_INS)
        if err:
            return err
        from django.db.models import Count, Max, Min

        try:
            days = min(max(int(request.query_params.get('days', 30)), 1), 366)
        except (TypeError, ValueError):
            days = 30
        today = timezone.localdate()
        start = today - timedelta(days=days - 1)

        # One pass over the window, bucketed by IST day in Python. The window
        # is at most a year of sign-ins, and counting them here rather than in
        # SQL is what makes the same numbers come out on SQLite and MySQL.
        # It always reaches back 30 days even when the chart is showing 7, so
        # that the "last 30 days" figure beside it does not shrink to the
        # chart's range -- the two are answering different questions.
        seen = {}                       # IST date -> {'logins': n, 'people': {ids}}
        for user_id, created in (PortalSession.objects
                                 .filter(created_at__gte=ist_day_start(
                                     min(start, today - timedelta(days=29))))
                                 .values_list('user_id', 'created_at')):
            d = timezone.localtime(created, IST).date()
            row = seen.setdefault(d, {'logins': 0, 'people': set()})
            row['logins'] += 1
            row['people'].add(user_id)

        daily = []
        for i in range(days):
            d = today - timedelta(days=i)
            row = seen.get(d)
            daily.append({'date': d.isoformat(), 'people': len(row['people']) if row else 0,
                          'logins': row['logins'] if row else 0})

        def people_since(d):
            """How many different people signed in on or after day `d`."""
            people = set()
            for day, row in seen.items():
                if day >= d:
                    people |= row['people']
            return len(people)

        try:
            pick = date.fromisoformat(request.query_params.get('date') or today.isoformat())
        except ValueError:
            pick = today
        on_day = (PortalSession.objects
                  .filter(created_at__gte=ist_day_start(pick),
                          created_at__lt=ist_day_start(pick + timedelta(days=1)))
                  .values('user__name', 'user__email', 'user__department')
                  .annotate(logins=Count('id'), first=Min('created_at'), last=Max('created_at'))
                  .order_by('first'))

        return Response({
            'summary': {
                'today_people': people_since(today),
                'today_logins': seen.get(today, {}).get('logins', 0),
                'week_people': people_since(today - timedelta(days=6)),
                'month_people': people_since(today - timedelta(days=29)),
                'ever_people': PortalSession.objects.values('user').distinct().count(),
                'total_people': PortalUser.objects.filter(is_active=True).count(),
            },
            'daily': daily,
            'day': {
                'date': pick.isoformat(),
                'people': [{
                    'name': r['user__name'], 'email': r['user__email'],
                    'department': r['user__department'], 'logins': r['logins'],
                    'first': local_str(r['first'], '%I:%M %p'), 'last': local_str(r['last'], '%I:%M %p'),
                } for r in on_day],
            },
        })
