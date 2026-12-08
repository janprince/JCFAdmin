from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.contrib.auth.views import LoginView, LogoutView
from django.urls import include, path
from django.views.generic import RedirectView

from studies.views import verify_page

urlpatterns = [
    path('', RedirectView.as_view(url='/dashboard/', permanent=False)),
    path('dashboard/', include('dashboard.urls')),
    path('login/', LoginView.as_view(template_name='accounts/login.html'), name='login'),
    path('logout/', LogoutView.as_view(), name='logout'),
    path('contacts/profile/', include('profiles.urls')),
    path('contacts/', include('members.urls')),
    path('support/', include('support.urls')),
    path('consultations/', include('consultations.urls')),
    path('guidance/', include('guidance.urls')),
path('staff/', include('staff_mgmt.urls')),
    path('teachings/', include('teachings.urls')),
    path('groups/', include('groups.urls')),
    path('programs/', include('programs.urls')),
    path('engagement/', include('engagement.urls')),
    path('practices/', include('practices.urls')),
    path('music/', include('music.urls')),
    path('media-library/', include('media_library.urls')),
    path('activities/', include('activities.urls')),
    path('students/', include('studies.urls')),
    # Public certificate verification (D-169) — no sign-in. The QR on a
    # certificate can point here until the website has its own page.
    path('verify/', verify_page, name='certificate_verify_index'),
    path('verify/<str:code>/', verify_page, name='certificate_verify_page'),
    # Public website content management
    path('events/', include('events.urls')),
    path('blog/', include('blog.urls')),
    path('centres/', include('centres.urls')),
    path('causes/', include('causes.urls')),
    path('shop/', include('shop.urls')),
    path('website/', include('website.urls')),
    # Innerspace student platform (drbaffourjan.com)
    path('innerspace/', include('innerspace.urls')),
    # Public API for Next.js website
    path('api/', include('config.api_urls')),
    # Mobile app API (versioned)
    path('api/mobile/v1/', include('mobile_api.urls')),
    path('admin/', admin.site.urls),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
