from django.urls import path

from boletas import api

app_name = "boletas"

urlpatterns = [
    path("api/estado/", api.estado, name="api_estado"),
    path("api/escanear/", api.escanear, name="api_escanear"),
    path("api/dividir/", api.dividir_cuenta, name="api_dividir"),
    path("api/openapi.json", api.openapi_json, name="api_openapi"),
    path("api/docs/", api.docs, name="api_docs"),
]
