from django.urls import path

from . import views

urlpatterns = [
    path('me/', views.MeView.as_view()),
    path('overview/', views.OverviewView.as_view()),
    path('departments/', views.DepartmentsView.as_view()),
    path('workforce/', views.WorkforceView.as_view()),
    path('analytics/', views.AnalyticsView.as_view()),
    path('movement/', views.MovementView.as_view()),
    path('requisitions/', views.RequisitionsView.as_view()),
    path('requisitions/<int:pk>/act/', views.RequisitionActView.as_view()),
    path('requisitions/<int:pk>/withdraw/', views.RequisitionWithdrawView.as_view()),
    path('requisitions/<int:pk>/fill/', views.RequisitionFillView.as_view()),
    path('requisitions/<int:pk>/remind/', views.RequisitionRemindView.as_view()),
    path('budget/', views.BudgetView.as_view()),
    path('roles/', views.RolesView.as_view()),
    path('access/', views.AccessView.as_view()),
    path('roster/', views.RosterView.as_view()),
    path('people/', views.PeopleView.as_view()),
    path('export/', views.ExportView.as_view()),
]
