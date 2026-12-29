from django.urls import path

from . import views

urlpatterns = [
    path('products/', views.NpdProductListView.as_view()),
    path('products/<int:pk>/', views.NpdProductDetailView.as_view()),
    path('products/<int:pk>/updates/', views.NpdUpdateView.as_view()),
    path('products/<int:pk>/stages/<int:stage>/', views.NpdStageNoteView.as_view()),
    path('products/<int:pk>/stages/<int:stage>/files/', views.NpdAttachmentUploadView.as_view()),
    path('products/<int:pk>/files/<int:fid>/', views.NpdAttachmentFileView.as_view()),
    path('products/<int:pk>/briefs/', views.NpdBriefView.as_view()),
    path('products/<int:pk>/remove/', views.NpdRemoveView.as_view()),
    path('products/<int:pk>/halt/', views.NpdHaltView.as_view()),
    path('products/<int:pk>/access/', views.NpdAccessView.as_view()),
    path('people/', views.NpdPeopleView.as_view()),
    path('employees/', views.NpdEmployeesView.as_view()),
    path('reset/', views.NpdResetView.as_view()),
    path('mail-preview/', views.mail_preview),
    path('managers/', views.NpdManagersView.as_view()),
]
