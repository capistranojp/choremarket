from django.urls import path

from . import views

app_name = "notifications"
urlpatterns = [
    path("panel/", views.panel, name="panel"),
    path("read/", views.read_all, name="read"),
    path("live/", views.live, name="live"),
    path("device/", views.register_device, name="device"),
]
