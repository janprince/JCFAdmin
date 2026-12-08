"""Rate limits for the mobile API.

DRF's ScopedRateThrottle reads ``request.user.is_authenticated``. Mobile
token auth puts a ``Contact`` on ``request.user``, which has no such
attribute, so the stock class crashes on any signed-in request. This one
keys on the signed-in contact when there is one, otherwise on the IP.
"""
from rest_framework.throttling import ScopedRateThrottle


class MobileScopedRateThrottle(ScopedRateThrottle):
    def get_cache_key(self, request, view):
        contact = getattr(getattr(request, 'auth', None), 'contact', None)
        ident = f'contact-{contact.pk}' if contact is not None else self.get_ident(request)
        return self.cache_format % {'scope': self.scope, 'ident': ident}
