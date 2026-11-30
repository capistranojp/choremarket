from django.urls import path

from . import views

urlpatterns = [
    path("", views.home, name="home"),
    path("search/", views.search, name="search"),
    path("providers/<int:pk>/", views.provider, name="provider"),
    path("services/mine/", views.my_services, name="my_services"),
    path("services/new/", views.service_form, name="service_new"),
    path("services/<int:pk>/edit/", views.service_form, name="service_edit"),
    path("services/<int:pk>/", views.detail, name="detail"),
]
