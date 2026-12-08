from django.urls import path

from . import views

app_name = 'support'

urlpatterns = [
    path('problems/', views.ProblemListView.as_view(), name='problem_list'),
    path('problems/<int:pk>/', views.ProblemDetailView.as_view(), name='problem_detail'),
    path('problems/<int:pk>/screenshot/', views.problem_screenshot, name='problem_screenshot'),
    path('requests/', views.RequestListView.as_view(), name='request_list'),
    path('requests/<str:kind>/<int:pk>/', views.RequestDetailView.as_view(), name='request_detail'),
    path('faq/', views.FaqListView.as_view(), name='faq_list'),
    path('faq/add/', views.FaqCreateView.as_view(), name='faq_create'),
    path('faq/<int:pk>/edit/', views.FaqUpdateView.as_view(), name='faq_update'),
    path('faq/<int:pk>/delete/', views.FaqDeleteView.as_view(), name='faq_delete'),
    path('settings/', views.SettingsView.as_view(), name='settings'),
]
