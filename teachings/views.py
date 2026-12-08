from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.urls import reverse_lazy
from django.views.generic import ListView, CreateView, UpdateView

from django.db import transaction

from .forms import (
    ChapterFormSet, ModuleFormSet, ResourceFormSet, SeriesForm, TeachingForm,
    TopicForm)
from .models import Teaching, TeachingSeries, TeachingTopic


class TeachingListView(LoginRequiredMixin, ListView):
    model = Teaching
    template_name = 'teachings/teaching_list.html'
    context_object_name = 'teachings'
    paginate_by = 50

    def get_queryset(self):
        qs = Teaching.objects.all().order_by('-id')
        q = self.request.GET.get('q')
        if q:
            qs = qs.filter(topic__icontains=q)
        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['search_query'] = self.request.GET.get('q', '')
        context['form'] = TeachingForm()
        return context


class TeachingCreateView(LoginRequiredMixin, CreateView):
    model = Teaching
    form_class = TeachingForm
    template_name = 'teachings/teaching_list.html'
    success_url = reverse_lazy('teachings:teaching_list')

    def form_valid(self, form):
        messages.success(self.request, 'Teaching added.')
        return super().form_valid(form)

    def form_invalid(self, form):
        messages.warning(self.request, 'Please correct the errors below.')
        context = self.get_context_data(form=form)
        context['teachings'] = Teaching.objects.all().order_by('-id')
        return self.render_to_response(context)


class TeachingUpdateView(LoginRequiredMixin, UpdateView):
    """Edit a teaching with its chapters (design 5.5) and resources
    (design 5.11) together."""

    model = Teaching
    form_class = TeachingForm
    template_name = 'teachings/teaching_form.html'
    success_url = reverse_lazy('teachings:teaching_list')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        if 'chapters' not in context:
            context['chapters'] = ChapterFormSet(
                self.request.POST or None, instance=self.object,
                prefix='chapters')
        if 'resources' not in context:
            context['resources'] = ResourceFormSet(
                self.request.POST or None, self.request.FILES or None,
                instance=self.object, prefix='resources')
        return context

    def form_valid(self, form):
        chapters = ChapterFormSet(
            self.request.POST, instance=self.object, prefix='chapters')
        resources = ResourceFormSet(
            self.request.POST, self.request.FILES, instance=self.object,
            prefix='resources')
        if not chapters.is_valid() or not resources.is_valid():
            messages.warning(self.request, 'Please correct the errors below.')
            return self.render_to_response(self.get_context_data(
                form=form, chapters=chapters, resources=resources))
        with transaction.atomic():
            response = super().form_valid(form)
            chapters.instance = self.object
            chapters.save()
            resources.instance = self.object
            resources.save()
        messages.success(self.request, 'Teaching updated.')
        return response


class SeriesListView(LoginRequiredMixin, ListView):
    model = TeachingSeries
    template_name = 'teachings/series_list.html'
    context_object_name = 'series_list'
    paginate_by = 50


class _SeriesModulesMixin:
    """The series form with its modules inline (design 5.10): a course's
    modules, in order, each holding lessons picked on the teaching form."""

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        if 'modules' not in context:
            context['modules'] = ModuleFormSet(
                self.request.POST or None, instance=self.object,
                prefix='modules')
        return context

    def form_valid(self, form):
        modules = ModuleFormSet(
            self.request.POST, instance=form.instance, prefix='modules')
        if not modules.is_valid():
            messages.warning(self.request, 'Please correct the module errors below.')
            return self.render_to_response(
                self.get_context_data(form=form, modules=modules))
        with transaction.atomic():
            response = super().form_valid(form)
            modules.instance = self.object
            modules.save()
        messages.success(self.request, self.success_message)
        return response


class SeriesCreateView(LoginRequiredMixin, _SeriesModulesMixin, CreateView):
    model = TeachingSeries
    form_class = SeriesForm
    template_name = 'teachings/series_form.html'
    success_url = reverse_lazy('teachings:series_list')
    success_message = 'Series created.'


class SeriesUpdateView(LoginRequiredMixin, _SeriesModulesMixin, UpdateView):
    model = TeachingSeries
    form_class = SeriesForm
    template_name = 'teachings/series_form.html'
    success_url = reverse_lazy('teachings:series_list')
    success_message = 'Series updated.'


class TopicListView(LoginRequiredMixin, ListView):
    model = TeachingTopic
    template_name = 'teachings/topic_list.html'
    context_object_name = 'topics'
    paginate_by = 100


class TopicCreateView(LoginRequiredMixin, CreateView):
    model = TeachingTopic
    form_class = TopicForm
    template_name = 'teachings/topic_form.html'
    success_url = reverse_lazy('teachings:topic_list')

    def form_valid(self, form):
        messages.success(self.request, 'Topic created.')
        return super().form_valid(form)


class TopicUpdateView(LoginRequiredMixin, UpdateView):
    model = TeachingTopic
    form_class = TopicForm
    template_name = 'teachings/topic_form.html'
    success_url = reverse_lazy('teachings:topic_list')

    def form_valid(self, form):
        messages.success(self.request, 'Topic updated.')
        return super().form_valid(form)
