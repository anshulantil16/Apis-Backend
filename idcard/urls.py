from django.urls import path

from . import views

urlpatterns = [
    path('me/', views.MyIdCardView.as_view()),
    path('me/photo/', views.MyIdCardPhotoView.as_view()),
    path('all/', views.AllIdCardsView.as_view()),
    path('all/download/', views.IdCardsDownloadView.as_view()),
    path('people/<int:pk>/', views.PersonIdCardView.as_view()),
    path('people/<int:pk>/photo/', views.PersonIdCardPhotoView.as_view()),
    path('directory/', views.DirectorySearchView.as_view()),
    path('reset/', views.IdCardsResetView.as_view()),
]
