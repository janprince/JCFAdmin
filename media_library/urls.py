from django.urls import path

from . import views

app_name = 'media_library'

urlpatterns = [
    path('wallpapers/', views.WallpaperListView.as_view(), name='wallpaper_list'),
    path('wallpapers/add/', views.WallpaperCreateView.as_view(), name='wallpaper_create'),
    path('wallpapers/<int:pk>/edit/', views.WallpaperUpdateView.as_view(), name='wallpaper_update'),
    path('wallpapers/<int:pk>/delete/', views.WallpaperDeleteView.as_view(), name='wallpaper_delete'),
    path('media-kit/', views.MediaKitListView.as_view(), name='mediakit_list'),
    path('media-kit/add/', views.MediaKitCreateView.as_view(), name='mediakit_create'),
    path('media-kit/<int:pk>/edit/', views.MediaKitUpdateView.as_view(), name='mediakit_update'),
    path('media-kit/<int:pk>/delete/', views.MediaKitDeleteView.as_view(), name='mediakit_delete'),
]
