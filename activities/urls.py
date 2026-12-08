from django.urls import path

from . import views

app_name = 'activities'

urlpatterns = [
    path('', views.ActivityListView.as_view(), name='activity_list'),
    path('add/', views.ActivityCreateView.as_view(), name='activity_create'),
    path('<int:pk>/edit/', views.ActivityUpdateView.as_view(), name='activity_update'),
    # Online Q&A & meetings (design 10): host moderation.
    path('<int:pk>/session/', views.SessionModerationView.as_view(), name='session_moderation'),
    path('<int:pk>/session/questions/<int:qid>/', views.session_question_action, name='session_question_action'),
    path('<int:pk>/session/attendance/<int:contact_id>/', views.session_mark_attendance, name='session_mark_attendance'),
    path('special-days/', views.SpecialDayListView.as_view(), name='special_day_list'),
    path('special-days/add/', views.SpecialDayCreateView.as_view(), name='special_day_create'),
    path('special-days/<int:pk>/edit/', views.SpecialDayUpdateView.as_view(), name='special_day_update'),
]
