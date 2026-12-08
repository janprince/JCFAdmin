"""
Public API endpoints for the JCF website.
All endpoints are read-only (GET) unless noted otherwise.
"""
import json
import logging

from django.urls import path
from django.utils import timezone
from rest_framework import generics, status
from rest_framework.response import Response
from rest_framework.views import APIView

from events.models import Event
from events.serializers import EventSerializer

from blog.models import Post
from blog.serializers import PostSerializer, PostListSerializer

from django.db.models import Count, Q

from centres.models import Centre
from centres.serializers import CentreSerializer, CentreListSerializer

from causes.models import Cause
from causes.serializers import CauseSerializer, CauseListSerializer

from website.models import (
    GalleryItem, VolunteerOpportunity, Testimonial,
    TeamMember, ImpactStat,
)
from website.serializers import (
    GalleryItemSerializer, VolunteerOpportunitySerializer,
    TestimonialSerializer, TeamMemberSerializer, ImpactStatSerializer,
    ContactSubmissionSerializer, VolunteerApplicationSerializer,
    JoinCentreRequestSerializer, NewsletterSubscriberSerializer,
)


# --- Events ---

class EventListAPIView(generics.ListAPIView):
    serializer_class = EventSerializer

    def get_queryset(self):
        qs = Event.objects.filter(is_published=True).select_related('category')
        filter_type = self.request.query_params.get('filter')
        if filter_type == 'upcoming':
            from django.utils import timezone
            qs = qs.filter(date__gte=timezone.now().date())
        elif filter_type == 'past':
            from django.utils import timezone
            qs = qs.filter(date__lt=timezone.now().date())
        return qs


class EventDetailAPIView(generics.RetrieveAPIView):
    serializer_class = EventSerializer
    queryset = Event.objects.filter(is_published=True).select_related('category')
    lookup_field = 'slug'


# --- Blog ---

class PostListAPIView(generics.ListAPIView):
    serializer_class = PostListSerializer

    def get_queryset(self):
        qs = Post.objects.filter(status='published').select_related('author', 'category')
        category = self.request.query_params.get('category')
        if category:
            qs = qs.filter(category__name__iexact=category)
        return qs


class PostDetailAPIView(generics.RetrieveAPIView):
    serializer_class = PostSerializer
    queryset = Post.objects.filter(status='published').select_related('author', 'category').prefetch_related('tags')
    lookup_field = 'slug'


# --- Centres ---

class CentreListAPIView(generics.ListAPIView):
    serializer_class = CentreListSerializer
    queryset = Centre.objects.filter(is_active=True).annotate(
        member_count=Count('members'),
    )


class CentreDetailAPIView(generics.RetrieveAPIView):
    serializer_class = CentreSerializer
    queryset = Centre.objects.filter(is_active=True).annotate(
        member_count=Count('members'),
    )
    lookup_field = 'slug'


# --- Causes ---

class CauseListAPIView(generics.ListAPIView):
    serializer_class = CauseListSerializer
    queryset = Cause.objects.filter(is_active=True).select_related('category')


class CauseDetailAPIView(generics.RetrieveAPIView):
    serializer_class = CauseSerializer
    queryset = Cause.objects.filter(is_active=True).select_related('category')
    lookup_field = 'slug'


# --- Website content (read-only) ---

class GalleryListAPIView(generics.ListAPIView):
    serializer_class = GalleryItemSerializer

    def get_queryset(self):
        qs = GalleryItem.objects.filter(is_published=True)
        category = self.request.query_params.get('category')
        if category:
            qs = qs.filter(category__iexact=category)
        return qs


class VolunteerOpportunityListAPIView(generics.ListAPIView):
    serializer_class = VolunteerOpportunitySerializer
    queryset = VolunteerOpportunity.objects.filter(is_active=True)
    pagination_class = None


class TestimonialListAPIView(generics.ListAPIView):
    serializer_class = TestimonialSerializer
    # D-61: staff-entered quotes as before; a member's testimony only once
    # published and only with their website consent. Avatars of app
    # testimonies are never sent (the app takes no photos yet, D-283).
    queryset = Testimonial.objects.filter(
        is_published=True, status=Testimonial.Status.PUBLISHED,
    ).filter(Q(source=Testimonial.Source.STAFF) | Q(website_consent=True))
    pagination_class = None


class TeamMemberListAPIView(generics.ListAPIView):
    serializer_class = TeamMemberSerializer
    queryset = TeamMember.objects.filter(is_active=True)
    pagination_class = None


class ImpactStatListAPIView(generics.ListAPIView):
    serializer_class = ImpactStatSerializer
    queryset = ImpactStat.objects.all()
    pagination_class = None


# --- Form submissions (POST only) ---

class ContactSubmissionCreateAPIView(generics.CreateAPIView):
    serializer_class = ContactSubmissionSerializer


class VolunteerApplicationCreateAPIView(generics.CreateAPIView):
    serializer_class = VolunteerApplicationSerializer


class JoinCentreRequestCreateAPIView(generics.CreateAPIView):
    serializer_class = JoinCentreRequestSerializer


class NewsletterSubscribeAPIView(generics.CreateAPIView):
    serializer_class = NewsletterSubscriberSerializer


# --- Donations (Paystack) ---

logger = logging.getLogger(__name__)


class DonationVerifyAPIView(APIView):
    """
    POST /api/donations/verify/
    The website calls this after a successful Paystack payment. We verify the
    transaction with Paystack, then record the gift through causes.services
    (one donation per reference; registration payments are refused).
    """

    def post(self, request):
        from causes import services
        from causes.models import Donation
        from causes.paystack import verify_transaction

        reference = str(request.data.get('reference', '')).strip()
        if not reference:
            return Response(
                {'error': 'reference is required'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if services.reference_not_a_gift(reference):
            return Response(
                {'error': 'This payment is not a donation'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if Donation.objects.filter(paystack_reference=reference).exists():
            return Response({'status': 'already_processed'})

        tx = verify_transaction(reference)
        if tx is None:
            return Response(
                {'error': 'Payment verification failed'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if services.is_not_a_gift(tx, reference):
            return Response(
                {'error': 'This payment is not a donation'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # The website may start checkout in the browser without metadata, so
        # the cause it sends is used only when the transaction carries none.
        donation, created = services.record_paystack_donation(
            tx, reference, fallback_cause_id=request.data.get('cause_id'),
        )
        if not created:
            return Response({'status': 'already_processed'})

        return Response({
            'status': 'success',
            'donation_id': donation.id,
            'amount': str(donation.amount),
            'currency': donation.currency,
        }, status=status.HTTP_201_CREATED)


class PaystackWebhookAPIView(APIView):
    """
    POST /api/webhook/paystack/
    Paystack sends webhook events here as a safety net for both the website and
    the app. We verify the signature, then for each charge.success:
      - a programme registration payment confirms that registration;
      - a JCF Organic purchase (metadata kind shop_order, reference
        JCF-SHOP-…) is recorded on its order, never as a donation;
      - a monthly partnership's first gift is recorded and starts its
        subscription; a subscription charge is recorded against its
        partnership (section 18);
      - anything else is recorded as a donation, once per reference.
    Other subscription events go to causes.monthly.handle_webhook_event.
    """

    def post(self, request):
        signature = request.META.get('HTTP_X_PAYSTACK_SIGNATURE', '')
        if not signature:
            return Response(status=status.HTTP_400_BAD_REQUEST)

        from causes.paystack import validate_webhook_signature
        if not validate_webhook_signature(request.body, signature):
            logger.warning('Paystack webhook: invalid signature')
            return Response(status=status.HTTP_400_BAD_REQUEST)

        try:
            payload = json.loads(request.body)
        except json.JSONDecodeError:
            return Response(status=status.HTTP_400_BAD_REQUEST)

        event = payload.get('event')
        data = payload.get('data') or {}
        if not isinstance(data, dict):
            data = {}
        if event != 'charge.success':
            # Monthly partnerships (section 18): subscription created,
            # disabled, or an invoice that failed. Everything else is
            # acknowledged and ignored.
            from causes import monthly
            handled = monthly.handle_webhook_event(event, data)
            return Response({'status': handled or 'ignored'})

        reference = data.get('reference', '')

        if not reference:
            return Response(status=status.HTTP_400_BAD_REQUEST)

        from causes import services

        if services.is_registration_payment(data, reference):
            registration = services.confirm_registration_payment(data, reference)
            logger.info('Paystack webhook: registration payment ref=%s -> %s',
                        reference, registration.reference if registration else 'unmatched')
            # Always 200: Paystack retries otherwise, and problems are logged for staff.
            return Response({'status': 'registration'})

        # JCF Organic purchases (section 19, D-27): recorded on their order,
        # once per reference, and never as a donation. Checked after
        # registrations (unchanged) and before monthly giving and the
        # donation fallback.
        from shop import services as shop_services

        if shop_services.is_shop_payment(data, reference):
            order, created = shop_services.confirm_payment(data, reference)
            logger.info('Paystack webhook: shop payment ref=%s -> %s', reference,
                        order.reference if order else 'unmatched')
            return Response({'status': 'shop_order' if created else 'already_processed'})

        from causes import monthly

        if monthly.is_setup_payment(data):
            # A monthly partnership's first gift: recorded once, then the
            # subscription is started from the card.
            _donation, created, _gift = monthly.confirm_setup(data, reference)
            return Response({'status': 'success' if created else 'already_processed'})

        gift = monthly.subscription_gift_for(data)
        if gift is not None:
            _donation, created = monthly.record_subscription_charge(data, reference, gift)
            return Response({'status': 'success' if created else 'already_processed'})

        _donation, created = services.record_paystack_donation(data, reference)
        if not created:
            return Response({'status': 'already_processed'})

        logger.info('Paystack webhook: recorded donation ref=%s', reference)
        return Response({'status': 'success'})


# --- URL patterns ---

app_name = 'api'

urlpatterns = [
    # Events
    path('events/', EventListAPIView.as_view(), name='event_list'),
    path('events/<slug:slug>/', EventDetailAPIView.as_view(), name='event_detail'),

    # Blog
    path('posts/', PostListAPIView.as_view(), name='post_list'),
    path('posts/<slug:slug>/', PostDetailAPIView.as_view(), name='post_detail'),

    # Centres
    path('centres/', CentreListAPIView.as_view(), name='centre_list'),
    path('centres/<slug:slug>/', CentreDetailAPIView.as_view(), name='centre_detail'),

    # Causes
    path('causes/', CauseListAPIView.as_view(), name='cause_list'),
    path('causes/<slug:slug>/', CauseDetailAPIView.as_view(), name='cause_detail'),

    # Website content
    path('gallery/', GalleryListAPIView.as_view(), name='gallery_list'),
    path('volunteer-opportunities/', VolunteerOpportunityListAPIView.as_view(), name='volunteer_list'),
    path('testimonials/', TestimonialListAPIView.as_view(), name='testimonial_list'),
    path('team/', TeamMemberListAPIView.as_view(), name='team_list'),
    path('impact-stats/', ImpactStatListAPIView.as_view(), name='impact_stats'),

    # Form submissions (POST only)
    path('contact/', ContactSubmissionCreateAPIView.as_view(), name='contact_submit'),
    path('volunteer-apply/', VolunteerApplicationCreateAPIView.as_view(), name='volunteer_apply'),
    path('join-centre/', JoinCentreRequestCreateAPIView.as_view(), name='join_centre'),
    path('newsletter/', NewsletterSubscribeAPIView.as_view(), name='newsletter_subscribe'),

    # Donations (Paystack)
    path('donations/verify/', DonationVerifyAPIView.as_view(), name='donation_verify'),
    path('webhook/paystack/', PaystackWebhookAPIView.as_view(), name='paystack_webhook'),
]
