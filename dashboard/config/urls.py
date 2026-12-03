from django.urls import path

from board import views

urlpatterns = [
    path("", views.overview, name="overview"),
    path("trades/", views.trades, name="trades"),
    path("breakdown/", views.breakdown, name="breakdown"),
    path("missed/", views.missed, name="missed"),
    path("reports/", views.reports, name="reports"),
    path("reports/<str:name>/", views.report_view, name="report"),
    path("health", views.health),
]
