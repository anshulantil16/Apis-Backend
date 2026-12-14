"""AdminPulse access control — email OTP login with four roles.

Role resolution order: SUPER_ADMIN_EMAIL constant > AdminUser table (whose
`scope` field says 'admin' or 'it_support') > default Employee. Any
@apisindia.com address may log in (as at least Employee) — unlike SalesIQ,
this is a company-wide utility, not a revenue-sensitive tool, so the bar for
entry is "you work here," not an explicit allowlist.
"""
import os
import secrets
from django.conf import settings
from django.core.cache import cache
from ..api_base import HelpDeskAPIView
from rest_framework.response import Response

from ..models import AdminUser
from ..people import name_for

# Hard-coded, not an env default — matches the SalesIQ precedent of keeping
# the super-admin identity a deliberate code change, not a stray env var.
SUPER_ADMIN_EMAIL = 'anshul@apisindia.com'
_OTP_TTL = 300
_OTP_MAX_ATTEMPTS = 5
_COMPANY_DOMAIN = '@apisindia.com'

# ── the session the OTP was supposed to be buying ────────────────────────
#
# Verifying the code used to return nothing but the email and role, and the
# browser remembered them. Every privileged call then said who it was by
# putting that email in its own request body, and the server believed it.
#
# So the login was decorative. Anyone could approve a ticket, grant themselves
# Admin, or POST to /reset/ -- which deletes every ticket, booking and
# employee -- simply by sending somebody else's address, and the super
# admin's is a constant in this file. No code, no email, no account needed.
#
# Verification now mints a token, held server-side in the cache (the database
# cache, so it is shared across gunicorn workers), and the caller proves who
# they are by sending it back. The email in a request body is data about the
# request, never a claim about its sender.
_SESSION_TTL = 12 * 3600
_SESSION_PREFIX = 'roompulse_session_'


def issue_session(email):
    """-> an opaque token standing for a verified sign-in."""
    token = secrets.token_urlsafe(32)
    cache.set(_SESSION_PREFIX + token, (email or '').strip().lower(),
              timeout=_SESSION_TTL)
    return token


def portal_identity(request):
    """-> who the intranet says is behind this request, grant or no grant.

    Deliberately separate from portal_session_email() below: this answers
    "who is signed in to the dashboard", which is a question about identity,
    while that one answers "may this person open Help Desk", which is a
    question about access. session_email() needs the first on its own -- see
    the stale-session rule there.

    Some Help Desk code answers a stand-in request rather than a real one --
    Ask APIS builds one out of the few fields the views read
    (`assistant._as_request`). Such a request carries no headers at all
    beyond the Help Desk token, so there is no intranet session behind it by
    construction, and asking for one must not be how the endpoint fails.
    """
    if not hasattr(request, 'META'):
        return ''
    try:
        from accounts.auth import current_session
    except Exception:          # accounts not installed in some future split
        return ''
    session = current_session(request)
    if not session:
        return ''
    return (session.user.email or '').strip().lower()


def portal_session_email(request):
    """-> the intranet sign-in behind this request, or '' if there is none.

    Help Desk sits on the intranet dashboard, and until this existed opening
    it meant signing in a second time: a second address, a second code out of
    a second mail, for a person the portal had already identified a moment
    earlier. Two doors to the same building, and the slow one was the inner.

    So an intranet session is accepted as proof of identity here. What it
    proves is only WHO: the role still comes from resolve_role() below -- the
    super admin constant, then the AdminUser roster, then the directory -- so
    nobody gains or loses a permission by arriving through this door rather
    than the OTP screen. The two paths answer to exactly the same roster.

    It is accepted only from somebody granted the Help Desk tile. The portal
    already decides who may open which tool, and silently ignoring that here
    would make Help Desk the one tool whose grant did not mean anything.
    Anyone who is not granted it still has the OTP screen, so this takes
    nobody's access away either -- it only removes a second sign-in from the
    people who were always going to get in.
    """
    try:
        from accounts.auth import current_session
        from accounts.models import AppKey
    except Exception:          # accounts not installed in some future split
        return ''
    session = current_session(request)
    if not session:
        return ''
    user = session.user
    if not user.can_open(AppKey.HELPDESK):
        return ''
    return (user.email or '').strip().lower()


def session_email(request):
    """-> the verified email behind this request, or '' if unproven.

    Read from a header, never from the body: a body field is something the
    caller is telling us, and identity cannot be one of those.

    Two headers can carry it -- Help Desk's own token, minted at OTP
    verification, and the intranet's own Bearer session
    (see portal_session_email).

    **Where they disagree, the intranet wins.** The Help Desk token used to,
    on the reasoning that it was the more specific claim; on a shared laptop
    that is precisely wrong. A Help Desk sign-in lives in the browser for
    twelve hours, so the next person to use that machine signs in to the
    dashboard as themselves and Help Desk still answers as whoever used it
    before -- their tickets, their queue, their name on anything raised. That
    is not a stale cache, it is the wrong person.

    So the dashboard session is the one that decides. It is the session the
    page is being opened inside, and it was proven more recently than the
    token sitting in local storage. A Help Desk token naming somebody else is
    treated as what it is -- a leftover -- and ignored.

    Note the order of the two portal calls: identity is settled BEFORE the
    Help Desk tile is consulted. Somebody signed in to the dashboard without
    that grant, on a machine carrying a colleague's leftover Help Desk
    session, gets nothing and is asked to sign in -- never the colleague.
    """
    token = (request.headers.get('X-AdminPulse-Session') or '').strip()
    bearer = ''
    auth = (request.headers.get('Authorization') or '').strip()
    if auth.lower().startswith('bearer '):
        bearer = auth[7:].strip()

    helpdesk = ''
    for candidate in (token, bearer):
        if candidate:
            found = cache.get(_SESSION_PREFIX + candidate)
            if found:
                helpdesk = found
                break

    who = portal_identity(request)
    if not who:
        return helpdesk            # no dashboard session: pure OTP, unchanged
    if helpdesk and helpdesk == who:
        return helpdesk            # same person, own token: unchanged
    # Either no Help Desk token, or one belonging to somebody else. The
    # dashboard decides -- and only if Help Desk is granted to them.
    return portal_session_email(request)


def revoke_session(request):
    token = (request.headers.get('X-AdminPulse-Session') or '').strip()
    if token:
        cache.delete(_SESSION_PREFIX + token)


def _dev_login():
    """Same PORTAL_DEV_LOGIN flag the main portal and Goal Setting use — on a
    developer's machine there is no SMTP configured, so send_mail always
    fails and nobody can ever receive a code to sign in with. Off unless
    PORTAL_DEV_LOGIN=1 is in their own .env; absent from every deployed one."""
    return bool(getattr(settings, 'PORTAL_DEV_LOGIN', False))


def resolve_role(email):
    """-> the role behind a verified address, or None if it belongs to nobody.

    An employee is somebody ON THE DIRECTORY, not somebody with the right
    domain. The rule used to be "anything @apisindia.com", which shut out most
    of the company: of the people in the directory, roughly a quarter have a
    company address and the rest have the personal ones HRMS holds. It also
    let in any address at that domain whether or not a person was behind it.

    The domain is kept as a fallback so that nobody who can sign in today is
    locked out by this -- somebody newly joined, or missing from a sync.
    """
    email = (email or '').strip().lower()
    if email == SUPER_ADMIN_EMAIL:
        return 'super_admin'
    admin = AdminUser.objects.filter(email=email).first()
    if admin:
        return admin.scope  # 'admin' or 'it_support'

    from ..directory import in_directory
    if in_directory(email):
        return 'employee'
    if email.endswith(_COMPANY_DOMAIN):
        return 'employee'
    return None


def _mask(email):
    try:
        name, dom = email.split('@', 1)
        head = name[:2] if len(name) > 2 else name[:1]
        return f"{head}{'*' * max(1, len(name) - len(head))}@{dom}"
    except Exception:
        return email


class RoomPulseLoginView(HelpDeskAPIView):
    """POST { action: 'send_otp' | 'verify_otp', email, otp }"""

    def post(self, request):
        action = str(request.data.get('action') or '').strip()
        email = str(request.data.get('email') or '').strip().lower()

        if action == 'send_otp':
            if not email or '@' not in email:
                return Response({'error': 'Please enter a valid email address.'}, status=400)
            role = resolve_role(email)
            if not role:
                return Response({'error': 'Please use your @apisindia.com email address.'},
                                status=403)

            code = f"{secrets.randbelow(1000000):06d}"
            cache.set(f'roompulse_otp_{email}', {'code': code, 'attempts': 0}, timeout=_OTP_TTL)

            # See _dev_login() above — this is the one place a code is ever
            # exposed in the response, and it cannot happen on a server since
            # PORTAL_DEV_LOGIN is absent from every deployed .env.
            if _dev_login():
                print(f'[roompulse] dev sign-in code for {email}: {code}')
                return Response({'message': f'Login code sent to {_mask(email)}',
                                 'masked_email': _mask(email), 'expires_in': _OTP_TTL,
                                 'dev_otp': code})

            try:
                from django.core.mail import send_mail
                send_mail(
                    subject='APIS Help Desk — Login Code',
                    message=(f"Your Help Desk login code is:\n\n    {code}\n\n"
                            f"Valid for 5 minutes. Do not share it with anyone.\n\n"
                            f"— APIS Help Desk"),
                    from_email=(getattr(settings, 'OFFER_LETTER_EMAIL_HOST_USER', None)
                               or settings.EMAIL_HOST_USER or settings.DEFAULT_FROM_EMAIL),
                    recipient_list=[email],
                    fail_silently=False,
                )
            except Exception as e:
                cache.delete(f'roompulse_otp_{email}')
                return Response({'error': f'Could not send the login code: {e}'}, status=500)

            return Response({'message': f'Login code sent to {_mask(email)}',
                             'masked_email': _mask(email), 'expires_in': _OTP_TTL})

        if action == 'verify_otp':
            code = str(request.data.get('otp') or '').strip()
            key = f'roompulse_otp_{email}'
            saved = cache.get(key)
            if not saved:
                return Response({'error': 'That code has expired. Request a new one.'}, status=400)
            if saved.get('attempts', 0) >= _OTP_MAX_ATTEMPTS:
                cache.delete(key)
                return Response({'error': 'Too many incorrect attempts. Request a new code.'},
                                status=429)
            if code and secrets.compare_digest(str(saved.get('code')), code):
                cache.delete(key)
                role = resolve_role(email)
                # The name the company knows them by, not a prettied-up
                # email prefix -- that is where "Anshulantil01" and
                # "2022Bth005" were coming from, and the session name is
                # carried onto everything this person then does.
                return Response({'success': True, 'email': email, 'role': role,
                                 'name': name_for(email),
                                 'token': issue_session(email),
                                 'expires_in': _SESSION_TTL})
            saved['attempts'] = saved.get('attempts', 0) + 1
            cache.set(key, saved, timeout=_OTP_TTL)
            left = _OTP_MAX_ATTEMPTS - saved['attempts']
            return Response({'error': f'Incorrect code. {left} attempt(s) remaining.'}, status=400)

        if action == 'logout':
            revoke_session(request)
            return Response({'success': True})

        return Response({'error': 'Invalid action.'}, status=400)
