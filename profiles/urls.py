from django.urls import path

from . import views

app_name = 'profiles'

urlpatterns = [
    path('changes/', views.ChangeQueueView.as_view(), name='change_queue'),
    path('changes/<int:pk>/', views.ChangeReviewView.as_view(), name='change_review'),
    path('changes/<int:pk>/photo/', views.request_photo, name='request_photo'),
    path('<int:contact_pk>/photo/', views.contact_photo, name='contact_photo'),
    path('<int:contact_pk>/card/', views.card_action, name='card_action'),
    path('card/<str:code>/', views.card_verify, name='card_verify'),
]
