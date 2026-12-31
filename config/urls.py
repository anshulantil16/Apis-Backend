"""
URL configuration for config project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.0/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.urls import path, include, re_path
from django.conf import settings
from django.conf.urls.static import static
from django.http import Http404
from django.views.static import serve


def no_media(request, path):
    """A media path that is deliberately not served here.

    Policy documents are read through policies.views.PolicyDocumentFileView,
    which streams them marked `inline` and applies the register's own
    visibility rule. Serving the same file from /media/ as well would hand
    out an unmarked copy the browser saves to Downloads, and would show a
    document still awaiting approval to anyone holding its link.
    """
    raise Http404


urlpatterns = [
    path('admin/', admin.site.urls),
    path('api/accounts/', include('accounts.urls')),
    path('api/user_management/', include('user_management.urls')),
    path('api/performance/', include('performance.urls')),
    path('api/appraisal/',   include('appraisal.urls')),
    path('api/goalsetting/', include('goalsetting.urls')),
    path('api/eom/',         include('eom.urls')),
    path('api/pms/',         include('pms.urls')),
    path('api/tada/',        include('tada.urls')),
    path('api/sales/',       include('sales.urls')),
    path('api/roompulse/',   include('roompulse.urls')),
    path('api/referrals/',   include('referrals.urls')),
    path('api/vacancies/',   include('vacancies.urls')),
    path('api/wall/',        include('wall.urls')),
    path('api/noticeboard/', include('noticeboard.urls')),
    path('api/policies/',    include('policies.urls')),
    path('api/chat/',        include('chat.urls')),
    path('api/ctc/',         include('ctc.urls')),
    path('api/npd/',         include('npd.urls')),
    path('api/manpowerplan/', include('manpowerplan.urls')),
    path('api/marketwatch/', include('marketwatch.urls')),
    path('api/insurance/',   include('insurance.urls')),
    path('api/attendance/',  include('attendance.urls')),
    path('api/manpower/',    include('manpower.urls')),
    path('api/nominations/', include('nominations.urls')),
    path('api/idcard/',      include('idcard.urls')),
    # Company Mailer - one personally addressed mail to every employee.
    path('api/broadcast/',   include('accounts.broadcast_urls')),
    # Before the catch-all below: see no_media.
    re_path(r'^media/(?P<path>policies/.*)$', no_media),
    # Chat attachments are read through chat.views.AttachmentView, which
    # checks the caller is in the conversation first. See no_media.
    re_path(r'^media/(?P<path>chat/.*)$', no_media),
    # NPD stage attachments are read through npd.views.NpdAttachmentFileView,
    # which checks the caller may see the product. See no_media.
    re_path(r'^media/(?P<path>npd/.*)$', no_media),
    # Always serve media files (works in both DEBUG and production mode)
    re_path(r'^media/(?P<path>.*)$', serve, {'document_root': settings.MEDIA_ROOT}),
]
