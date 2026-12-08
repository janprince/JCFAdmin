from django.urls import path

from . import views

app_name = 'guidance'

urlpatterns = [
    path('', views.GuidanceInboxView.as_view(), name='inbox'),
    path('<int:pk>/', views.GuidanceThreadView.as_view(), name='thread'),
    path('<int:pk>/<str:action>/', views.guidance_action, name='action'),
]
