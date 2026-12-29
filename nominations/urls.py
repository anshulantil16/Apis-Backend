from django.urls import path

from . import views

urlpatterns = [
    path('me/', views.MyNominationsView.as_view()),
    # The second step. Its own endpoint because it is its own activity --
    # own send, own lock, own winner. See ResolutionView.
    path('resolution/', views.ResolutionView.as_view()),
    path('people/', views.PeopleView.as_view()),
    path('results/', views.ResultsView.as_view()),
    path('results/download/', views.ResultsDownloadView.as_view()),
    path('participation/', views.ParticipationView.as_view()),
    path('cycles/', views.CyclesView.as_view()),
    path('cycles/announce/', views.AnnounceView.as_view()),
    path('cycles/clear/', views.ClearPersonView.as_view()),
    path('cycles/reset/', views.ResetCycleView.as_view()),
    path('cycles/award/', views.ResolutionAwardView.as_view()),
]
