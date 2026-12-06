from django.shortcuts import redirect
from django.urls import include, path

urlpatterns = [
    path("", lambda request: redirect("boletas:api_docs")),
    path("boletas/", include("boletas.urls")),
]
