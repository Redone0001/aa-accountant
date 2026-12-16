from django.urls import path

from accountant import views

app_name = "accountant"
urlpatterns = [
    path("", views.index, name="index"),
    path("dashboard/<int:pk>/", views.dashboard, name="dashboard"),
    path("dashboard/<int:pk>/transactions/", views.transactions, name="transactions"),
    path(
        "dashboard/<int:pk>/transactions/<int:entry_pk>/",
        views.transaction_detail,
        name="transaction_detail",
    ),
    path("export/", views.export, name="export"),
    path("sources/", views.sources, name="sources"),
    path("connect/", views.connect, name="connect"),
    path("sources/<int:pk>/sync/", views.sync, name="sync"),
]
