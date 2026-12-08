import os
import environ
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

env = environ.Env(DEBUG=(bool, False))
env_file = BASE_DIR / '.env'
if env_file.exists():
    environ.Env.read_env(env_file)

SECRET_KEY = env('SECRET_KEY')
DEBUG = env('DEBUG')
ALLOWED_HOSTS = env.list('ALLOWED_HOSTS', default=['*'])
CSRF_TRUSTED_ORIGINS = env.list('CSRF_TRUSTED_ORIGINS', default=[
    'https://*.up.railway.app',
    'https://jancosmicfoundation.org',
    'https://*.jancosmicfoundation.org',
])

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    # Third-party
    'rest_framework',
    'corsheaders',
    'storages',
    'phonenumber_field',
    # Existing apps
    'accounts',
    'members',
    'consultations',
    'guidance',
'staff_mgmt',
    'teachings',
    'dashboard',
    # Public website content
    'events',
    'blog',
    'centres',
    'causes',
    'website',
    'programs',
    'engagement',
    'groups',
    'practices',
    'music',
    'media_library',
    'activities',
    'studies',
    'shop',
    'profiles',
    'support',
    # Mobile app API
    'mobile_api',
    # Innerspace student platform (separate, Prisma-owned database)
    'innerspace',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.locale.LocaleMiddleware',
    'corsheaders.middleware.CorsMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'config.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'config.wsgi.application'

DATABASES = {
    'default': env.db('DATABASE_URL', default='postgres://localhost:5432/jcf_management'),
}

# ---------------------------------------------------------------------------
# Innerspace platform database (drbaffourjan.com)
#
# Owned by Prisma, hosted separately. Django reads and writes it but never
# migrates it — InnerspaceRouter.allow_migrate refuses every operation against
# this alias, so `manage.py migrate` cannot touch the schema.
#
# Point INNERSPACE_DATABASE_URL at Supabase's *session* pooler or the direct
# connection. Do not set OPTIONS['server_side_binding'] = True: Django's
# default client-side binding is what lets Postgres coerce our plain strings
# into its native enum types (MembershipStatus, PaymentProvider).
# ---------------------------------------------------------------------------
INNERSPACE_DATABASE_URL = env('INNERSPACE_DATABASE_URL', default='')

if INNERSPACE_DATABASE_URL:
    DATABASES['innerspace'] = env.db_url_config(INNERSPACE_DATABASE_URL)
    DATABASES['innerspace'].update({
        'CONN_MAX_AGE': 0,
        # Transaction-pooled connections do not support named cursors.
        'DISABLE_SERVER_SIDE_CURSORS': True,
    })

DATABASE_ROUTERS = ['innerspace.routers.InnerspaceRouter']

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

AUTH_USER_MODEL = 'accounts.User'

AUTHENTICATION_BACKENDS = [
    'accounts.backends.EmailBackend',
    'django.contrib.auth.backends.ModelBackend',
]

LANGUAGE_CODE = 'en-us'

# Wave-1 app languages: the API honours Accept-Language for server-generated
# text (Django/DRF built-in messages now; our own strings are gettext-wrapped
# and translate once .po files land).
LANGUAGES = [
    ('en', 'English'),
    ('fr', 'Français'),
    ('es', 'Español'),
    ('de', 'Deutsch'),
    ('pt', 'Português'),
]
TIME_ZONE = 'Africa/Accra'
USE_I18N = True
USE_TZ = True

STATIC_URL = '/static/'
STATICFILES_DIRS = [BASE_DIR / 'static']
STATIC_ROOT = BASE_DIR / 'staticfiles'

MEDIA_ROOT = BASE_DIR / 'media'

# ---------------------------------------------------------------------------
# Cloudflare R2 Storage (S3-compatible)
# ---------------------------------------------------------------------------
CLOUDFLARE_R2_BUCKET = env('CLOUDFLARE_R2_BUCKET', default='')

if CLOUDFLARE_R2_BUCKET:
    STORAGES = {
        'default': {
            'BACKEND': 'storages.backends.s3boto3.S3Boto3Storage',
            'OPTIONS': {
                'access_key': env('CLOUDFLARE_R2_ACCESS_KEY_ID'),
                'secret_key': env('CLOUDFLARE_R2_SECRET_ACCESS_KEY'),
                'bucket_name': CLOUDFLARE_R2_BUCKET,
                'endpoint_url': env('CLOUDFLARE_R2_ENDPOINT'),
                # R2 requires a region; 'auto' avoids malformed SigV4 requests
                # (without it recent botocore sends a bad HeadObject → 400).
                'region_name': 'auto',
                'custom_domain': env('CLOUDFLARE_R2_PUBLIC_DOMAIN', default=''),
                'default_acl': None,
                'querystring_auth': False,
                'object_parameters': {
                    'CacheControl': 'public, max-age=31536000, immutable',
                },
                'file_overwrite': False,
            },
        },
        'staticfiles': {
            'BACKEND': 'whitenoise.storage.CompressedStaticFilesStorage',
        },
    }
    MEDIA_URL = f'https://{env("CLOUDFLARE_R2_PUBLIC_DOMAIN", default="")}/'
else:
    MEDIA_URL = '/media/'
    if not DEBUG:
        STORAGES = {
            'staticfiles': {
                'BACKEND': 'whitenoise.storage.CompressedStaticFilesStorage',
            },
        }

# Profile photos (design 20, D-81, D-316). NEVER the public media bucket:
# a private R2 bucket (no public domain), or — for development and tests
# only — a folder no URL serves. With neither, photo uploads are off.
CLOUDFLARE_R2_ACCESS_KEY_ID = env('CLOUDFLARE_R2_ACCESS_KEY_ID', default='')
CLOUDFLARE_R2_SECRET_ACCESS_KEY = env('CLOUDFLARE_R2_SECRET_ACCESS_KEY', default='')
CLOUDFLARE_R2_ENDPOINT = env('CLOUDFLARE_R2_ENDPOINT', default='')
PROFILE_PHOTO_BUCKET = env('PROFILE_PHOTO_BUCKET', default='')
PROFILE_PHOTOS_LOCAL = env.bool('PROFILE_PHOTOS_LOCAL', default=DEBUG)
PROFILE_PHOTOS_ROOT = BASE_DIR / 'private_media'

LOGIN_URL = '/login/'
LOGIN_REDIRECT_URL = '/dashboard/'
LOGOUT_REDIRECT_URL = '/login/'

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# Consultations & guidance (designs 11–12, D-34, D-261, D-270).
CONSULTATION_CONFIRM_DAYS = env.int('CONSULTATION_CONFIRM_DAYS', default=2)
CONSULTATION_OFFICE_PHONE = env('CONSULTATION_OFFICE_PHONE', default='')
GUIDANCE_REPLY_DAYS = env.int('GUIDANCE_REPLY_DAYS', default=14)

PHONENUMBER_DEFAULT_REGION = 'GH'

# Canonical public site, used to build share links for app content.
PUBLIC_SITE_URL = env('PUBLIC_SITE_URL', default='https://www.jancosmicfoundation.org')

# The student path a locked teaching points to (Learn design 5.2, 5.13).
# Open decision D-130: name and page are server values so they can change
# without an app release.
STUDENT_PATH_NAME = env('STUDENT_PATH_NAME', default='InnerSpace path')
STUDENT_PATH_URL = env('STUDENT_PATH_URL', default=f'{PUBLIC_SITE_URL}/innerspace')

# Certificates (Practice design 6.19–6.22, D-169). The QR code on every
# certificate encodes CERTIFICATE_VERIFY_BASE_URL + the certificate ID.
# JCFAdmin serves a public page at /verify/<id>/ itself; point this at
# https://<api host>/verify/ until the website's /verify page exists.
CERTIFICATE_VERIFY_BASE_URL = env(
    'CERTIFICATE_VERIFY_BASE_URL', default=f'{PUBLIC_SITE_URL}/verify/')

# Email (Google SMTP by default; override with console backend in dev)
EMAIL_BACKEND = env('EMAIL_BACKEND', default='django.core.mail.backends.smtp.EmailBackend')
EMAIL_HOST = 'smtp.gmail.com'
EMAIL_PORT = 587
EMAIL_USE_TLS = True
EMAIL_HOST_USER = env('EMAIL_HOST_USER', default='')
EMAIL_HOST_PASSWORD = env('EMAIL_HOST_PASSWORD', default='')
DEFAULT_FROM_EMAIL = env('DEFAULT_FROM_EMAIL', default='JCF <noreply@jancosmicfoundation.org>')

# Arkesel SMS
ARKESEL_API_KEY = env('ARKESEL_API_KEY', default='')
ARKESEL_SENDER_ID = env('ARKESEL_SENDER_ID', default='JCF')

# Django REST Framework
REST_FRAMEWORK = {
    'DEFAULT_PAGINATION_CLASS': 'rest_framework.pagination.PageNumberPagination',
    'PAGE_SIZE': 20,
    'DEFAULT_THROTTLE_RATES': {
        # Anti-enumeration: request-code reveals whether a contact exists
        # (the designed UX), so lookups are tightly limited per IP.
        'request_code': '10/min',
        # Certificate IDs are sequential, so public lookups are limited
        # per IP to make walking the numbers slow (D-169, D-193).
        'certificate_verify': '30/min',
        # Report a problem is open to guests (D-325); FAQ votes likewise.
        'problem_report': '10/hour',
        'faq_helpful': '60/hour',
    },
    'DEFAULT_PERMISSION_CLASSES': [
        'rest_framework.permissions.AllowAny',
    ],
}

# CORS — allow the public website to access the API
CORS_ALLOWED_ORIGINS = env.list('CORS_ALLOWED_ORIGINS', default=[
    'http://localhost:3000',
    'http://127.0.0.1:3000',
])
CORS_ALLOW_CREDENTIALS = True

# Firebase Cloud Messaging (push). Off until a service account is provisioned.
FCM_ENABLED = env.bool('FCM_ENABLED', default=False)

# Paystack
PAYSTACK_SECRET_KEY = env('PAYSTACK_SECRET_KEY', default='')
# Public key is safe to ship to clients; served to the app at runtime so it can
# rotate without an app release.
PAYSTACK_PUBLIC_KEY = env('PAYSTACK_PUBLIC_KEY', default='')
# Paystack's callback_url for the app's in-app checkout (7.18). The app's web
# view closes when it reaches it. Blank = this server's
# /api/mobile/v1/payments/return/ (built from the request's host).
PAYMENT_RETURN_URL = env('PAYMENT_RETURN_URL', default='')


# --- Mobile app bootstrap -------------------------------------------------
# Maintenance is a settings flag, not a database row: it has to be switchable
# during an incident in which the database may itself be the problem.
MOBILE_MAINTENANCE = env.bool('MOBILE_MAINTENANCE', default=False)
MOBILE_MAINTENANCE_TITLE = env('MOBILE_MAINTENANCE_TITLE', default='')
MOBILE_MAINTENANCE_MESSAGE = env('MOBILE_MAINTENANCE_MESSAGE', default='')
MOBILE_MAINTENANCE_ALLOW_OFFLINE = env.bool(
    'MOBILE_MAINTENANCE_ALLOW_OFFLINE', default=True)
# When the app is expected back, as an ISO 8601 datetime (e.g.
# 2026-12-04T14:30:00Z). Shown on the maintenance screen; optional.
MOBILE_MAINTENANCE_UNTIL = env('MOBILE_MAINTENANCE_UNTIL', default='')

# Sign-in is by email only (owner decision, Dec 2026). Set to True to accept
# phone numbers again (SMS codes via Arkesel); the code path is kept.
MOBILE_PHONE_SIGNIN = env.bool('MOBILE_PHONE_SIGNIN', default=False)
