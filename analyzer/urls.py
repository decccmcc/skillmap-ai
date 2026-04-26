from django.urls import path

from . import views

urlpatterns = [
    path('', views.analyze, name='analyze'),
    path('results/<int:pk>/', views.results, name='results'),
]
