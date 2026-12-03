from django.urls import path

from .views_moderation import AdminActivityView, AdminModerationView
from .views_tree import TreeProfileDetailView, TreeProfileListView
from .views import (AdminBulkAccessView, AdminHrmsPreviewView, AdminLoginStatsView, AdminSessionsView, AdminSyncView,
                    CelebrationsView, TickerView, WishesView, WishesSeenView,
                    AdminUserDetailView, AdminUsersView,
                    LogoutView, MeView, MyProfileView, WelcomedView, RequestOTPView, VerifyOTPView)

urlpatterns = [
    # Sign-in
    path('portal/request-otp/', RequestOTPView.as_view()),
    path('portal/verify-otp/',  VerifyOTPView.as_view()),
    path('portal/me/',          MeView.as_view()),
    path('portal/me/welcomed/', WelcomedView.as_view()),
    # Your own record, as the company holds it. Only ever your own.
    path('portal/profile/',     MyProfileView.as_view()),

    # Birthdays, anniversaries and new joiners - any signed-in employee.
    path('portal/celebrations/', CelebrationsView.as_view()),
    # Wishes on those birthdays and anniversaries. GET is "what arrived for me
    # today"; POST sends one. Open to every signed-in employee, like the
    # celebrations feed it hangs off - see WishesView.
    path('portal/wishes/',       WishesView.as_view()),
    path('portal/wishes/seen/',  WishesSeenView.as_view()),

    # Live BSE share price for the dashboard banner.
    path('portal/ticker/',       TickerView.as_view()),
    path('portal/logout/',      LogoutView.as_view()),

    # Console (superadmin only)
    path('portal/admin/users/',                  AdminUsersView.as_view()),
    path('portal/admin/users/<int:user_id>/',    AdminUserDetailView.as_view()),
    path('portal/admin/bulk-access/',            AdminBulkAccessView.as_view()),
    path('portal/admin/sync/',                   AdminSyncView.as_view()),
    path('portal/admin/hrms-preview/',           AdminHrmsPreviewView.as_view()),
    path('portal/admin/sessions/',               AdminSessionsView.as_view()),
    path('portal/admin/sessions/<int:session_id>/', AdminSessionsView.as_view()),
    # The Sign-ins tool (superadmin, or anyone granted it).
    path('portal/sign-ins/',                     AdminLoginStatsView.as_view()),

    # Dashboard content: the approval queue and the audit trail.
    path('portal/admin/moderation/', AdminModerationView.as_view()),
    path('portal/admin/activity/',   AdminActivityView.as_view()),

    # APIS Tree card edits — any signed-in employee reads, editors write.
    path('tree/profiles/',               TreeProfileListView.as_view()),
    path('tree/profiles/<str:person_id>/', TreeProfileDetailView.as_view()),
]
