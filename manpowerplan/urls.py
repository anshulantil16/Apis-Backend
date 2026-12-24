from django.urls import path

from . import views

urlpatterns = [
    path('overview/', views.OverviewView.as_view()),
    path('departments/', views.DepartmentsView.as_view()),
    path('requisitions/', views.RequisitionsView.as_view()),
    path('requisitions/<int:pk>/act/', views.RequisitionActView.as_view()),
    path('requisitions/<int:pk>/withdraw/', views.RequisitionWithdrawView.as_view()),
    path('roles/', views.RolesView.as_view()),
    path('people/', views.PeopleView.as_view()),
]
