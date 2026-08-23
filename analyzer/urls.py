from django.urls import path

from . import views

urlpatterns = [
    path('', views.analyze, name='analyze'),
    path('results/<int:pk>/', views.results, name='results'),
    path('result/<str:token>/', views.analyze_results, name='analyze_results'),
    path('save/', views.save_analysis, name='save_analysis'),
    path('history/', views.history, name='history'),
]
