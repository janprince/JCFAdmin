"""
Mobile payments API: causes + Paystack donations.

Flow: the app calls `donations/initialize/`, which starts the Paystack
transaction server-side and stores the cause and the signed-in member on it.
After paying, the app calls `donations/verify/`. Both that call and the shared
Paystack webhook record the gift through `causes.services`, which takes the
cause and member from the transaction, records each reference once, and never
records a programme registration payment as a donation.
"""
from django.conf import settings
from rest_framework import generics, status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from decimal import Decimal, InvalidOperation

from causes import services
from causes.models import Cause, Donation
from causes.paystack import initialize_transaction, verify_transaction
from causes.serializers import CauseListSerializer, CauseSerializer, DonationSerializer
from .authentication import IsSignedIn, MobileTokenAuthentication


class PaymentConfigView(APIView):
    """Public Paystack key + currency for the client SDK."""

    authentication_classes = []
    permission_classes = []

    def get(self, request):
        return Response({
            'paystack_public_key': settings.PAYSTACK_PUBLIC_KEY,
            'currency': 'GHS',
        })


class CauseListView(generics.ListAPIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    serializer_class = CauseListSerializer
    queryset = Cause.objects.filter(is_active=True).select_related('category')


class CauseDetailView(generics.RetrieveAPIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    serializer_class = CauseSerializer
    lookup_field = 'slug'
    queryset = Cause.objects.filter(is_active=True).select_related('category')


class DonationInitializeView(APIView):
    """POST {amount, email, cause_id?} -> Paystack authorization_url + reference."""

    authentication_classes = [MobileTokenAuthentication]  # optional
    permission_classes = [AllowAny]

    def post(self, request):
        email = str(request.data.get('email', '')).strip()
        if request.auth and not email:
            email = request.auth.contact.email or ''
        if not email:
            return Response({'email': 'This field is required.'},
                            status=status.HTTP_400_BAD_REQUEST)
        try:
            amount = Decimal(str(request.data.get('amount', '0')))
        except (InvalidOperation, TypeError):
            amount = Decimal('0')
        if amount <= 0:
            return Response({'amount': 'Enter a valid amount.'},
                            status=status.HTTP_400_BAD_REQUEST)

        # What the gift is for and who gave it travel with the transaction, so
        # verify and the webhook agree even if the app closes mid-payment.
        metadata = {'kind': 'donation'}
        cause_id = request.data.get('cause_id')
        if cause_id:
            cause = Cause.objects.filter(id=cause_id, is_active=True).first() \
                if str(cause_id).isdigit() else None
            if cause is None:
                return Response({'cause_id': 'Choose an open cause.'},
                                status=status.HTTP_400_BAD_REQUEST)
            metadata['cause_id'] = cause.id
            metadata['custom_fields'] = [
                {'display_name': 'Cause', 'variable_name': 'cause_id', 'value': cause.id}
            ]
        if request.auth:
            metadata['contact_id'] = request.auth.contact.id

        data = initialize_transaction(email, int(amount * 100), metadata=metadata)
        if data is None:
            return Response({'detail': 'Could not start payment.'},
                            status=status.HTTP_502_BAD_GATEWAY)
        return Response({
            'authorization_url': data['authorization_url'],
            'reference': data['reference'],
        })


class DonationVerifyView(APIView):
    """POST {reference, cause_id?, is_anonymous?} -> verify + record a donation."""

    authentication_classes = [MobileTokenAuthentication]  # optional
    permission_classes = [AllowAny]

    def post(self, request):
        reference = str(request.data.get('reference', '')).strip()
        if not reference:
            return Response({'reference': 'This field is required.'},
                            status=status.HTTP_400_BAD_REQUEST)

        if services.reference_not_a_gift(reference):
            return Response({'detail': 'This payment is not a donation.'},
                            status=status.HTTP_400_BAD_REQUEST)

        existing = Donation.objects.filter(paystack_reference=reference).first()
        if existing:
            return Response(
                {'status': 'already_processed', 'donation': DonationSerializer(existing).data}
            )

        tx = verify_transaction(reference)
        if tx is None:
            return Response({'detail': 'Payment verification failed.'},
                            status=status.HTTP_400_BAD_REQUEST)
        if services.is_not_a_gift(tx, reference):
            return Response({'detail': 'This payment is not a donation.'},
                            status=status.HTTP_400_BAD_REQUEST)

        donation, created = services.record_paystack_donation(
            tx, reference,
            fallback_cause_id=request.data.get('cause_id'),
            fallback_contact=request.auth.contact if request.auth else None,
            is_anonymous=request.data.get('is_anonymous', False),
        )
        if not created:
            return Response(
                {'status': 'already_processed', 'donation': DonationSerializer(donation).data}
            )
        return Response(
            {'status': 'success', 'donation': DonationSerializer(donation).data},
            status=status.HTTP_201_CREATED,
        )


class MyDonationsView(generics.ListAPIView):
    """A logged-in member's donation history."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]
    serializer_class = DonationSerializer

    def get_queryset(self):
        return Donation.objects.filter(contact=self.request.auth.contact)
