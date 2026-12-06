from django.shortcuts import redirect
from django.urls import include, path

from boletas import auth

urlpatterns = [
    path("", lambda request: redirect("boletas:api_docs")),
    path("api/v1/auth/token", auth.token, name="auth_token"),
    path("boletas/", include("boletas.urls")),
]
