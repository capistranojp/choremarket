from django.urls import path

from . import photos, posts, safety, views

app_name = "bookings"
urlpatterns = [
    path("", views.mine, name="mine"),
    path("new/<int:package_id>/", views.create, name="create"),
    path("posts/", posts.posts, name="posts"),
    path("jobs/", posts.jobs, name="jobs"),
    path("posts/new/", posts.post_new, name="post_new"),
    path("posts/<int:pk>/delete/", posts.post_delete, name="post_delete"),
    path("posts/<int:pk>/accept/", posts.post_accept, name="post_accept"),
    path("photos/<int:pk>/file/", photos.photo_file, name="photo_file"),
    path("<int:pk>/safety/", safety.report, name="safety"),
    path("<int:pk>/photos/", photos.photos, name="photos"),
    path("<int:pk>/receipt/", views.receipt, name="receipt"),
    path("<int:pk>/verify/", views.verify, name="verify"),
    path("<int:pk>/review/", views.review, name="review"),
    path("<int:pk>/rate-client/", views.rate_client, name="rate_client"),
    path("<int:pk>/dispute/", views.open_dispute, name="dispute"),
    path("disputes/<int:pk>/respond/", views.dispute_respond, name="dispute_respond"),
    path("disputes/<int:pk>/", views.dispute_detail, name="dispute_detail"),
    path("disputes/<int:pk>/<slug:outcome>/", views.dispute_resolve, name="dispute_resolve"),
    path("<int:pk>/<slug:action>/", views.act, name="act"),
]
