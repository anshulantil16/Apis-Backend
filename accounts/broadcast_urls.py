"""Company Mailer routes - mounted at /api/broadcast/ in config/urls.py.

Its own module rather than more lines in accounts/urls.py: that file is the
identity layer's routing and already long, and this is a self-contained tool
that happens to live in the same app because it reads the directory.
"""
from django.urls import path

from .broadcast_views import (BroadcastFileView, BroadcastLogView,
                              BroadcastScheduleView, BroadcastSendView,
                              BroadcastTestView, BroadcastView)

urlpatterns = [
    path('',                   BroadcastView.as_view()),
    path('<str:which>/file/',  BroadcastFileView.as_view()),
    path('test/',              BroadcastTestView.as_view()),
    path('send/',              BroadcastSendView.as_view()),
    path('schedule/',          BroadcastScheduleView.as_view()),
    path('log/',               BroadcastLogView.as_view()),
]
