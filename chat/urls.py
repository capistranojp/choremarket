from django.urls import path

from . import views

app_name = "chat"
urlpatterns = [
    path("", views.inbox, name="inbox"),
    path("list/", views.thread_list, name="list"),
    path("with/<int:pk>/", views.direct, name="direct"),
    path("with/<int:pk>/messages/", views.direct_messages, name="direct_messages"),
    path("<int:pk>/", views.thread, name="thread"),
    path("<int:pk>/messages/", views.messages_partial, name="messages"),
]
