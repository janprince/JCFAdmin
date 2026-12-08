from django.urls import path

from . import views

app_name = 'shop'

urlpatterns = [
    path('', views.OrderListView.as_view(), name='order_list'),
    path('orders/<int:pk>/', views.OrderDetailView.as_view(), name='order_detail'),
    path('orders/<int:pk>/status/', views.OrderStatusView.as_view(), name='order_status'),
    path('pickup/', views.PickupDeskView.as_view(), name='pickup_desk'),
    path('refunds/', views.RefundsView.as_view(), name='refunds'),
    path('refunds/payments/<int:pk>/refunded/', views.DuplicateRefundedView.as_view(), name='duplicate_refunded'),
    path('products/', views.ProductListView.as_view(), name='product_list'),
    path('products/add/', views.ProductCreateView.as_view(), name='product_create'),
    path('products/<int:pk>/edit/', views.ProductUpdateView.as_view(), name='product_update'),
    path('categories/', views.CategoryListView.as_view(), name='category_list'),
    path('categories/add/', views.CategoryCreateView.as_view(), name='category_create'),
    path('categories/<int:pk>/edit/', views.CategoryUpdateView.as_view(), name='category_update'),
    path('zones/', views.ZoneListView.as_view(), name='zone_list'),
    path('zones/add/', views.ZoneCreateView.as_view(), name='zone_create'),
    path('zones/<int:pk>/edit/', views.ZoneUpdateView.as_view(), name='zone_update'),
    path('pickup-centres/', views.PickupCentreListView.as_view(), name='pickup_centre_list'),
    path('pickup-centres/add/', views.PickupCentreCreateView.as_view(), name='pickup_centre_create'),
    path('pickup-centres/<int:pk>/edit/', views.PickupCentreUpdateView.as_view(), name='pickup_centre_update'),
]
