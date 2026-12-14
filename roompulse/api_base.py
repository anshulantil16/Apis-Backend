"""The base class every Help Desk endpoint answers from.

Help Desk authenticates itself. Identity is the token minted at OTP
verification (`X-AdminPulse-Session`), or the intranet's own session where
somebody reached Help Desk from the dashboard -- see
`views/auth.session_email`. Either way the check happens inside the view,
through `views/perms`.

DRF is therefore told to stay out of it. The project installs SimpleJWT as
its default authentication, which parses the Authorization header as a JWT:
an intranet session token is opaque, not a JWT, so SimpleJWT rejected it and
answered 401 before a line of Help Desk code ran -- a perfectly good session
looking exactly like a refused one. The portal hit the same wall first and
solved it the same way (`accounts.auth.PortalScopedAPIView`); this is Help
Desk's copy of that decision, kept here rather than in `views/perms` only
because `perms` imports `views.auth`, which would otherwise import back.

Turning authentication off is not turning access control off: a view that
checks nothing answers everyone. Every view below must call `require_role`
or `require_signed_in`, and the ones meant to be open -- the login endpoint,
signed attachment links -- are open deliberately.
"""
from rest_framework.views import APIView


class HelpDeskAPIView(APIView):
    authentication_classes = []
    permission_classes = []
