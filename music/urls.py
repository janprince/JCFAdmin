from django.urls import path

from . import views

app_name = 'music'

urlpatterns = [
    path('', views.TrackListView.as_view(), name='track_list'),
    path('add/', views.TrackCreateView.as_view(), name='track_create'),
    path('<int:pk>/edit/', views.TrackUpdateView.as_view(), name='track_update'),
    path('playlists/', views.PlaylistListView.as_view(), name='playlist_list'),
    path('playlists/add/', views.PlaylistCreateView.as_view(), name='playlist_create'),
    path('playlists/<int:pk>/edit/', views.PlaylistUpdateView.as_view(), name='playlist_update'),
]
