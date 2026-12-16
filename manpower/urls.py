from django.urls import path

from . import views

urlpatterns = [
    path('template/',          views.ManpowerTemplateView.as_view()),
    path('uploads/',           views.ManpowerUploadListView.as_view()),
    path('uploads/<int:pk>/',  views.ManpowerUploadDetailView.as_view()),
    path('dashboard/',         views.ManpowerDashboardView.as_view()),
    path('rows/',              views.ManpowerRowsView.as_view()),
]
