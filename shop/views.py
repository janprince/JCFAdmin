"""The shop manager's dashboard (D-72): products, categories, delivery zones
and pickup centres; orders with their steps (packed → ready for pickup / out
for delivery → collected / delivered, D-73); pickup code checks at the desk
(D-74); and the refunds owed (D-75, D-76).

Open to superusers and to staff whose profile role is Admin, Administrator
or Shop manager.
"""
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views import View
from django.views.generic import CreateView, ListView, UpdateView

from . import services
from .forms import (
    CategoryForm, DeliveryZoneForm, ImageFormSet, PickupCentreForm, ProductForm, StatusForm,
    VariantFormSet,
)
from .models import Category, DeliveryZone, Order, OrderPayment, PickupCentre, Product

SHOP_ROLES = ('admin', 'administrator', 'shop_manager')


def is_shop_staff(user):
    if not user.is_authenticated:
        return False
    if user.is_superuser:
        return True
    profile = getattr(user, 'profile', None)
    return bool(profile and profile.role in SHOP_ROLES)


class ShopStaffMixin(LoginRequiredMixin, UserPassesTestMixin):
    def test_func(self):
        return is_shop_staff(self.request.user)


# --- Orders ----------------------------------------------------------------------

class OrderListView(ShopStaffMixin, ListView):
    template_name = 'shop/order_list.html'
    context_object_name = 'orders'
    paginate_by = 30

    def get_queryset(self):
        services.expire_due_orders()
        qs = Order.objects.select_related('pickup_centre__centre', 'delivery_zone').prefetch_related('items')
        status = self.request.GET.get('status', 'open')
        if status == 'open':
            qs = qs.filter(status__in=[Order.Status.PAID, Order.Status.PACKED,
                                       Order.Status.READY_FOR_PICKUP, Order.Status.OUT_FOR_DELIVERY])
        elif status in Order.Status.values:
            qs = qs.filter(status=status)
        fulfilment = self.request.GET.get('fulfilment')
        if fulfilment in Order.Fulfilment.values:
            qs = qs.filter(fulfilment=fulfilment)
        q = self.request.GET.get('q', '').strip()
        if q:
            qs = qs.filter(Q(reference__icontains=q) | Q(name__icontains=q) | Q(phone__icontains=q)
                           | Q(email__icontains=q))
        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['statuses'] = Order.Status.choices
        ctx['selected_status'] = self.request.GET.get('status', 'open')
        ctx['selected_fulfilment'] = self.request.GET.get('fulfilment', '')
        ctx['search_query'] = self.request.GET.get('q', '')
        orders, duplicates = services.refunds_due()
        ctx['refunds_count'] = orders.count() + duplicates.count()
        return ctx


class OrderDetailView(ShopStaffMixin, View):
    def get(self, request, pk):
        order = get_object_or_404(
            Order.objects.select_related('pickup_centre__centre', 'delivery_zone', 'contact')
            .prefetch_related('items', 'events__by', 'payments'), pk=pk)
        return render(request, 'shop/order_detail.html', {
            'order': order,
            'next_steps': [(s, Order.Status(s).label) for s in services.allowed_next(order)],
        })


class OrderStatusView(ShopStaffMixin, View):
    def post(self, request, pk):
        order = get_object_or_404(Order, pk=pk)
        form = StatusForm(request.POST)
        if not form.is_valid():
            messages.warning(request, 'Choose a step.')
            return redirect('shop:order_detail', pk=pk)
        d = form.cleaned_data
        try:
            services.set_status(order, d['status'], by=request.user, note=d['note'],
                                rider_name=d['rider_name'], rider_phone=d['rider_phone'], code=d['code'])
        except services.OrderRefused as e:
            messages.warning(request, e.detail or e.code)
        else:
            messages.success(request, f'{order.reference}: {Order.Status(d["status"]).label}.')
        return redirect('shop:order_detail', pk=pk)


class PickupDeskView(ShopStaffMixin, View):
    """The shop desk (D-74): find a ready order by its reference or by the
    customer's phone, check the 4-digit code, hand it over."""

    def get(self, request):
        q = request.GET.get('q', '').strip()
        orders = []
        if q:
            orders = (Order.objects.filter(status=Order.Status.READY_FOR_PICKUP)
                      .filter(Q(reference__icontains=q) | Q(phone__icontains=q) | Q(name__icontains=q))
                      .select_related('pickup_centre__centre')[:20])
        return render(request, 'shop/pickup_desk.html', {'orders': orders, 'search_query': q})


class RefundsView(ShopStaffMixin, View):
    def get(self, request):
        orders, duplicates = services.refunds_due()
        return render(request, 'shop/refunds.html', {'orders': orders, 'duplicates': duplicates})


class DuplicateRefundedView(ShopStaffMixin, View):
    """Record that a second payment for one order was refunded."""

    def post(self, request, pk):
        payment = get_object_or_404(OrderPayment, pk=pk, status=OrderPayment.Status.DUPLICATE)
        payment.refunded_at = timezone.now()
        payment.save(update_fields=['refunded_at'])
        services.log(payment.order, payment.order.status,
                     note=f'Second payment {payment.reference} refunded.', by=request.user)
        messages.success(request, f'{payment.reference} recorded as refunded.')
        return redirect('shop:refunds')


# --- Catalogue -------------------------------------------------------------------

class ProductListView(ShopStaffMixin, ListView):
    template_name = 'shop/product_list.html'
    context_object_name = 'products'
    paginate_by = 30

    def get_queryset(self):
        qs = Product.objects.select_related('category').prefetch_related('variants', 'images')
        q = self.request.GET.get('q', '').strip()
        if q:
            qs = qs.filter(title__icontains=q)
        category = self.request.GET.get('category')
        if category:
            qs = qs.filter(category_id=category)
        return qs.order_by('category__order', 'title')

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['categories'] = Category.objects.all()
        ctx['search_query'] = self.request.GET.get('q', '')
        ctx['selected_category'] = self.request.GET.get('category', '')
        return ctx


class ProductFormMixin(ShopStaffMixin):
    model = Product
    form_class = ProductForm
    template_name = 'shop/product_form.html'

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        instance = self.object if getattr(self, 'object', None) else None
        if self.request.method == 'POST':
            ctx['variants'] = VariantFormSet(self.request.POST, instance=instance, prefix='variants')
            ctx['images'] = ImageFormSet(self.request.POST, self.request.FILES, instance=instance,
                                         prefix='images')
        else:
            ctx['variants'] = VariantFormSet(instance=instance, prefix='variants')
            ctx['images'] = ImageFormSet(instance=instance, prefix='images')
        return ctx

    def form_valid(self, form):
        ctx = self.get_context_data(form=form)
        variants, images = ctx['variants'], ctx['images']
        if not (variants.is_valid() and images.is_valid()):
            messages.warning(self.request, 'Please correct the sizes or photos below.')
            return self.render_to_response(ctx)
        with transaction.atomic():
            self.object = form.save()
            variants.instance = self.object
            images.instance = self.object
            variants.save()
            images.save()
        messages.success(self.request, f'{self.object.title} saved.')
        return redirect('shop:product_list')

    def form_invalid(self, form):
        messages.warning(self.request, 'Please correct the errors below.')
        return super().form_invalid(form)


class ProductCreateView(ProductFormMixin, CreateView):
    pass


class ProductUpdateView(ProductFormMixin, UpdateView):
    pass


class SimpleListView(ShopStaffMixin, ListView):
    """Categories, delivery zones and pickup centres share one table page."""

    template_name = 'shop/simple_list.html'
    context_object_name = 'rows'
    title = ''
    add_url = ''
    edit_url = ''
    columns = ()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update({
            'title': self.title, 'add_url': reverse(self.add_url), 'edit_url': self.edit_url,
            'columns': [label for label, _ in self.columns],
            'table': [(row.pk, [self._cell(row, attr) for _, attr in self.columns]) for row in ctx['rows']],
        })
        return ctx

    @staticmethod
    def _cell(row, attr):
        value = row
        for part in attr.split('.'):
            value = getattr(value, part)
        if isinstance(value, bool):
            return 'Yes' if value else 'No'
        return value


class SimpleFormMixin(ShopStaffMixin):
    template_name = 'shop/simple_form.html'
    title = ''
    list_url = ''

    def get_success_url(self):
        return reverse(self.list_url)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['title'] = self.title
        ctx['list_url'] = reverse(self.list_url)
        return ctx

    def form_valid(self, form):
        messages.success(self.request, f'{self.title} saved.')
        return super().form_valid(form)


class CategoryListView(SimpleListView):
    model = Category
    title = 'Shop categories'
    add_url = 'shop:category_create'
    edit_url = 'shop:category_update'
    columns = (('Order', 'order'), ('Name', 'name'), ('Slug', 'slug'), ('Shown', 'is_active'))


class CategoryCreateView(SimpleFormMixin, CreateView):
    model = Category
    form_class = CategoryForm
    title = 'Category'
    list_url = 'shop:category_list'


class CategoryUpdateView(SimpleFormMixin, UpdateView):
    model = Category
    form_class = CategoryForm
    title = 'Category'
    list_url = 'shop:category_list'


class ZoneListView(SimpleListView):
    model = DeliveryZone
    title = 'Delivery zones'
    add_url = 'shop:zone_create'
    edit_url = 'shop:zone_update'
    columns = (('Name', 'name'), ('Region', 'region'), ('Fee (GHS)', 'fee'),
               ('Working days', 'max_days'), ('Active', 'is_active'))


class ZoneCreateView(SimpleFormMixin, CreateView):
    model = DeliveryZone
    form_class = DeliveryZoneForm
    title = 'Delivery zone'
    list_url = 'shop:zone_list'


class ZoneUpdateView(SimpleFormMixin, UpdateView):
    model = DeliveryZone
    form_class = DeliveryZoneForm
    title = 'Delivery zone'
    list_url = 'shop:zone_list'


class PickupCentreListView(SimpleListView):
    model = PickupCentre
    title = 'Pickup centres'
    add_url = 'shop:pickup_centre_create'
    edit_url = 'shop:pickup_centre_update'
    columns = (('Centre', 'centre.name'), ('Desk hours', 'desk_hours'),
               ('Ready after (working days)', 'ready_days'), ('Active', 'is_active'))

    def get_queryset(self):
        return PickupCentre.objects.select_related('centre')


class PickupCentreCreateView(SimpleFormMixin, CreateView):
    model = PickupCentre
    form_class = PickupCentreForm
    title = 'Pickup centre'
    list_url = 'shop:pickup_centre_list'


class PickupCentreUpdateView(SimpleFormMixin, UpdateView):
    model = PickupCentre
    form_class = PickupCentreForm
    title = 'Pickup centre'
    list_url = 'shop:pickup_centre_list'


