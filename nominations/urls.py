from django.urls import path

from . import views

urlpatterns = [
    path('me/', views.MyNominationsView.as_view()),
    path('people/', views.PeopleView.as_view()),
    path('departments/', views.DepartmentsView.as_view()),
    path('results/', views.ResultsView.as_view()),
    path('results/download/', views.ResultsDownloadView.as_view()),
    path('participation/', views.ParticipationView.as_view()),
    path('cycles/', views.CyclesView.as_view()),
    path('cycles/announce/', views.AnnounceView.as_view()),
]
