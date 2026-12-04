from django.contrib.auth import views as auth_views
from django.urls import path, reverse_lazy

from . import profile_page, reports, saved, schedule, views

urlpatterns = [
    path("signup/", views.signup, name="signup"),
    path("2fa/", views.staff_2fa, name="staff_2fa"),
    path("dashboard/", views.admin_dashboard, name="admin_dashboard"),
    path("posts/<int:pk>/<str:decision>/", views.review_post, name="review_post"),
    path("safety/<int:pk>/handled/", views.safety_handled, name="safety_handled"),
    path("payouts/<int:pk>/<slug:decision>/", views.payout_decide, name="payout_decide"),
    path("pictures/<int:pk>/<str:decision>/", views.review_picture, name="review_picture"),
    path("users/", views.users, name="users"),
    path("users/<int:pk>/<slug:action>/", views.user_status, name="user_status"),
    path("audit/", views.audit_log, name="audit_log"),
    path("reports/", reports.index, name="reports"),
    path("reports/<slug:dataset>.<slug:fmt>", reports.download, name="report_download"),
    path("providers/<int:pk>/id/", views.provider_id, name="provider_id"),
    path("providers/<int:pk>/<slug:decision>/", views.review_provider, name="review_provider"),
    path("verify-email/<str:token>/", views.verify_email, name="verify_email"),
    path("send-email-link/", views.send_email_link, name="send_email_link"),
    path("verify-phone/", views.verify_phone, name="verify_phone"),
    path("profile/", views.profile, name="profile"),
    path("calendar/", schedule.calendar, name="calendar"),
    path("people/<int:pk>/", profile_page.person, name="person"),
    path("saved/", saved.saved, name="saved"),
    path("saved/<int:pk>/toggle/", saved.toggle, name="saved_toggle"),
    path("post/", profile_page.post_save, name="post_save"),
    path("post/remove/", profile_page.post_delete, name="post_delete"),
    path("post/<int:pk>/report/", profile_page.post_report, name="post_report"),
    path("posts/profile/<int:pk>/<str:decision>/", profile_page.post_review, name="post_review"),  # under posts/, so it needs the staff second factor
    path("my-data/", views.my_data, name="my_data"),
    path("my-data/download/", views.export_data, name="export_data"),
    path("my-data/delete/", views.delete_account, name="delete_account"),
    path("login/", views.ThrottledLogin.as_view(), name="login"),
    path("password-reset/", views.ThrottledReset.as_view(), name="password_reset"),
    path("password-reset/sent/", auth_views.PasswordResetDoneView.as_view(template_name="accounts/password_reset_done.html"), name="password_reset_done"),
    path("reset/<uidb64>/<token>/", auth_views.PasswordResetConfirmView.as_view(template_name="accounts/password_reset_confirm.html", success_url=reverse_lazy("password_reset_complete")), name="password_reset_confirm"),
    path("reset/done/", auth_views.PasswordResetCompleteView.as_view(template_name="accounts/password_reset_complete.html"), name="password_reset_complete"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
]
