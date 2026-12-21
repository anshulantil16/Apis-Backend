from django.urls import path

from .punch_today import MyPunchView
from .views import MetaView, RecordsView

urlpatterns = [
    path("meta/",    MetaView.as_view()),
    path("records/", RecordsView.as_view()),
    path("my-punch/", MyPunchView.as_view()),
]
