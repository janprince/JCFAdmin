"""
Mobile content API: teachings (lessons) + series.

Access tiers (see tiers.py):
- General teachings are open to everyone, guests included.
- Private (premium) teachings open to students. A signed-in member who is
  not a student has a path to them, so they are listed with a lock and
  the path's name (design 5.2); a guest is not shown them at all.
- Opening a private teaching without access returns a *locked preview*
  (design 5.13) — title, meta, description, artwork and what opens it —
  rather than a bare 403, and never the media.

These views authenticate with MobileTokenAuthentication but allow anonymous
access (AllowAny); membership only controls private unlocking.
"""
from django.conf import settings
from django.db.models import Count, F, Q
from rest_framework import generics, serializers
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from teachings.models import (
    Teaching, TeachingProgress, TeachingSeries, TeachingTopic)
from . import tiers
from .authentication import MobileTokenAuthentication
from .models import SavedItem


def _contact(request):
    token = getattr(request, 'auth', None)
    return token.contact if token is not None else None


def _can_premium(request) -> bool:
    """True if the request carries a valid token for an active student."""
    return tiers.can_open_private(_contact(request))


def visible_teachings(contact):
    """Published teachings this caller may see listed.

    Private ones only when the caller has a path to them (tiers.py)."""
    qs = Teaching.objects.filter(status=Teaching.Status.PUBLISHED)
    if not tiers.has_path_to_private(contact):
        qs = qs.exclude(tier=Teaching.Tier.PREMIUM)
    return qs


def teaching_match(q):
    """Title, topic names and speaker — what Learn search matches
    (design 5.3)."""
    return (Q(topic__icontains=q) | Q(topics__name__icontains=q, topics__is_active=True)
            | Q(author__icontains=q))


# Length buckets for the filter sheet (design 5.4), in seconds.
LENGTHS = {
    'short': Q(duration_seconds__lt=600),
    'medium': Q(duration_seconds__gte=600, duration_seconds__lte=1800),
    'long': Q(duration_seconds__gt=1800),
}

KINDS = {
    'written': Q(lesson_type=Teaching.LessonType.WRITTEN),
    'video': Q(media_kind=Teaching.MediaKind.VIDEO) & ~Q(
        lesson_type=Teaching.LessonType.WRITTEN),
    'audio': Q(media_kind=Teaching.MediaKind.AUDIO) & ~Q(
        lesson_type=Teaching.LessonType.WRITTEN),
}

ORDERINGS = {
    'newest': ['-created_at', '-id'],
    'oldest': ['created_at', 'id'],
    'shortest': [F('duration_seconds').asc(nulls_last=True), '-created_at'],
    'longest': [F('duration_seconds').desc(nulls_last=True), '-created_at'],
    'course': ['order', 'id'],
}


def _multi(params, name):
    """`?language=english,twi` and `?language=english&language=twi` alike."""
    values = []
    for raw in params.getlist(name):
        values.extend(v.strip() for v in raw.split(',') if v.strip())
    return values


def filter_teachings(qs, params):
    """Apply the library's filters (designs 5.2–5.4). Unknown values are
    ignored rather than rejected, so an older app never gets an error."""
    if params.get('series'):
        qs = qs.filter(series__slug=params['series'])
    if params.get('format'):
        qs = qs.filter(format=params['format'])
    if params.get('tier'):
        qs = qs.filter(tier=params['tier'])

    kinds = [k for k in _multi(params, 'kind') if k in KINDS]
    if kinds:
        cond = Q()
        for kind in kinds:
            cond |= KINDS[kind]
        qs = qs.filter(cond)

    languages = _multi(params, 'language')
    valid = {c for c, _ in Teaching.Language.choices}
    languages = [lang for lang in languages if lang in valid]
    if languages:
        qs = qs.filter(language__in=languages)

    topics = _multi(params, 'topic')
    if topics:
        qs = qs.filter(topics__slug__in=topics)

    lengths = [n for n in _multi(params, 'length') if n in LENGTHS]
    if lengths:
        cond = Q()
        for name in lengths:
            cond |= LENGTHS[name]
        qs = qs.filter(cond)

    q = (params.get('search') or '').strip()
    if q:
        qs = qs.filter(teaching_match(q))

    if topics or q:
        qs = qs.distinct()
    return qs


def _path_name():
    return settings.STUDENT_PATH_NAME


# --- Serializers ---

class TopicSerializer(serializers.ModelSerializer):
    class Meta:
        model = TeachingTopic
        fields = ['slug', 'name']


class TeachingListSerializer(serializers.ModelSerializer):
    is_locked = serializers.SerializerMethodField()
    thumbnail_url = serializers.SerializerMethodField()
    series = serializers.SlugRelatedField(slug_field='slug', read_only=True)
    kind = serializers.ReadOnlyField()
    topics = serializers.SerializerMethodField()
    is_free = serializers.SerializerMethodField()
    path_name = serializers.SerializerMethodField()

    class Meta:
        model = Teaching
        fields = [
            'id', 'slug', 'topic', 'author', 'description', 'format',
            'language', 'tier', 'media_kind', 'lesson_type', 'kind',
            'duration_seconds', 'thumbnail_url', 'series', 'topics',
            'is_free', 'is_locked', 'path_name', 'view_count', 'created_at',
        ]

    def get_is_locked(self, obj):
        return obj.is_premium and not self.context.get('can_premium', False)

    def get_thumbnail_url(self, obj):
        return obj.thumbnail.url if obj.thumbnail else ''

    def get_topics(self, obj):
        return [{'slug': t.slug, 'name': t.name}
                for t in obj.topics.all() if t.is_active]

    def get_is_free(self, obj):
        return not obj.is_premium

    def get_path_name(self, obj):
        """What opens a locked teaching ("Students · InnerSpace path")."""
        return _path_name() if self.get_is_locked(obj) else ''


class TeachingDetailSerializer(TeachingListSerializer):
    media_url = serializers.SerializerMethodField()
    chapters = serializers.SerializerMethodField()
    share_url = serializers.SerializerMethodField()
    read_minutes = serializers.ReadOnlyField()
    translations = serializers.SerializerMethodField()
    series_position = serializers.SerializerMethodField()
    resources = serializers.SerializerMethodField()
    download = serializers.SerializerMethodField()

    class Meta(TeachingListSerializer.Meta):
        fields = TeachingListSerializer.Meta.fields + [
            'youtube_url', 'media_url', 'chapters', 'share_url',
            'downloadable', 'captions_url', 'body', 'read_minutes',
            'translations', 'series_position', 'resources', 'download',
        ]

    def get_download(self, obj):
        """What this reader may take offline (D-123, D-124); see
        downloads_api."""
        from .downloads_api import teaching_download_json
        return teaching_download_json(obj, self.context.get('contact'))

    def get_translations(self, obj):
        """The other published versions this reader may open ("Also in
        Twi", design 5.8). Empty unless staff linked them."""
        contact = self.context.get('contact')
        group = (obj.translation_group()
                 .filter(status=Teaching.Status.PUBLISHED)
                 .exclude(pk=obj.pk)
                 .order_by('language', 'id'))
        if not tiers.can_open_private(contact):
            group = group.exclude(tier=Teaching.Tier.PREMIUM)
        return [{'slug': t.slug, 'language': t.language, 'topic': t.topic}
                for t in group]

    def get_series_position(self, obj):
        """Where this teaching sits in its course: "3 of 6", the audio
        queue and the video player's "Next teaching" (designs 5.6, 5.7).
        Null outside a course."""
        return series_position(obj, self.context.get('contact'),
                               self.context.get('can_premium', False))

    def get_media_url(self, obj):
        return obj.media_url  # model property → R2 public URL

    def get_resources(self, obj):
        return resources_json(obj)

    def get_chapters(self, obj):
        return [{'at_seconds': c.at_seconds, 'title': c.title}
                for c in obj.chapters.all()]

    def get_share_url(self, obj):
        return share_url(obj)


def series_position(teaching, contact, can_premium):
    """Course order is `courses_api.COURSE_ORDER` (modules, then lessons),
    so "3 of 6" here matches the course page. Adds the module and the
    lessons either side for the lesson-in-a-course bar (design 5.11)."""
    from .courses_api import course_position
    position = course_position(teaching, contact)
    if position is None:
        return None
    lessons = position.pop('lessons')
    position['items'] = [{
        'id': t.id,
        'slug': t.slug,
        'topic': t.topic,
        'author': t.author,
        'kind': t.kind,
        'duration_seconds': t.duration_seconds,
        'thumbnail_url': t.thumbnail.url if t.thumbnail else '',
        'is_locked': t.is_premium and not can_premium,
    } for t in lessons]
    return position


def resources_json(teaching):
    """A lesson's resources (design 5.11). Only ever sent with an open
    teaching page: a resource follows its teaching's tier."""
    return [{
        'id': r.id,
        'title': r.title,
        'kind': r.kind,
        'url': r.link,
    } for r in teaching.resources.all() if r.link]


def share_url(teaching):
    base = settings.PUBLIC_SITE_URL.rstrip('/')
    return f'{base}/teachings/{teaching.slug}'


def locked_preview(teaching, contact):
    """What a reader without access may see (design 5.13): enough to know
    it is worth it and what opens it — never the media."""
    signed_in = tiers.is_signed_in(contact)
    series = teaching.series
    return {
        'locked': True,
        'id': teaching.id,
        'slug': teaching.slug,
        'topic': teaching.topic,
        'author': teaching.author,
        'description': teaching.description,
        'language': teaching.language,
        'tier': teaching.tier,
        'media_kind': teaching.media_kind,
        'lesson_type': teaching.lesson_type,
        'kind': teaching.kind,
        'duration_seconds': teaching.duration_seconds,
        'thumbnail_url': teaching.thumbnail.url if teaching.thumbnail else '',
        'series': series.slug if series else None,
        'topics': [{'slug': t.slug, 'name': t.name}
                   for t in teaching.topics.all() if t.is_active],
        'is_free': False,
        'is_locked': True,
        'share_url': share_url(teaching),
        'access': {
            'allowed': False,
            # A guest signs in first; a member is told about the path.
            'reason': 'tier' if signed_in else 'sign_in',
            'path_name': _path_name(),
            'level_name': series.title if series else '',
            'about_url': settings.STUDENT_PATH_URL,
        },
    }


class SeriesSerializer(serializers.BaseSerializer):
    """A course card (design 5.9) — see `courses_api.series_summary`.
    Counts, length and the audience badge are over what this caller may
    see; `progress` is null for a guest."""

    def to_representation(self, obj):
        from .courses_api import series_summary
        return series_summary(obj, self.context.get('contact'))


class PremiumContextMixin:
    """Adds `can_premium` to serializer context and authenticates (optionally)."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [AllowAny]

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        ctx['can_premium'] = _can_premium(self.request)
        ctx['contact'] = _contact(self.request)
        return ctx


# --- Views ---

class TeachingListView(PremiumContextMixin, generics.ListAPIView):
    """GET /teachings/ — the library (design 5.2).

    Filters: `kind` (video, audio, written), `topic` (slug), `length`
    (short < 10 min, medium 10–30, long > 30), `language`, each
    comma-separated or repeated; `series`, `format`, `tier`, `search`.
    `ordering`: newest (default), oldest, shortest, longest, course.
    `count_only=1` answers just `{"count": n}` — the filter sheet's
    "Show n teachings".
    """

    serializer_class = TeachingListSerializer

    def get_queryset(self):
        p = self.request.query_params
        qs = filter_teachings(visible_teachings(_contact(self.request)), p)
        ordering = p.get('ordering') or ('course' if p.get('series') else 'newest')
        qs = qs.order_by(*ORDERINGS.get(ordering, ORDERINGS['newest']))
        return qs.select_related('series').prefetch_related('topics')

    def list(self, request, *args, **kwargs):
        if request.query_params.get('count_only') in ('1', 'true'):
            return Response({'count': self.get_queryset().count()})
        return super().list(request, *args, **kwargs)


class TeachingFacetsView(APIView):
    """GET /teachings/facets/ — what the filter sheet and the content-
    language screen offer, with counts over what this caller may see.
    Only values that have content are returned (design 5.27)."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [AllowAny]

    def get(self, request):
        return Response(teaching_facets(_contact(request)))


def language_counts(contact):
    labels = dict(Teaching.Language.choices)
    rows = (visible_teachings(contact).values('language')
            .annotate(count=Count('id')).order_by('-count', 'language'))
    return [{'code': r['language'], 'label': labels.get(r['language'], r['language']),
             'count': r['count']} for r in rows if r['count']]


def teaching_facets(contact):
    visible = visible_teachings(contact)
    topics = (TeachingTopic.objects.filter(is_active=True)
              .annotate(count=Count('teachings', filter=Q(
                  teachings__in=visible), distinct=True))
              .filter(count__gt=0).order_by('order', 'name'))
    return {
        'total': visible.count(),
        'topics': [{'slug': t.slug, 'name': t.name, 'count': t.count}
                   for t in topics],
        'languages': language_counts(contact),
        'kinds': [{'kind': kind, 'count': visible.filter(cond).count()}
                  for kind, cond in KINDS.items()],
    }


class TeachingDetailView(PremiumContextMixin, generics.RetrieveAPIView):
    """GET /teachings/<slug>/ — the teaching page (design 5.5), or its
    locked preview (5.13) with `locked: true` for a reader without access."""

    serializer_class = TeachingDetailSerializer
    lookup_field = 'slug'
    queryset = (Teaching.objects.filter(status=Teaching.Status.PUBLISHED)
                .select_related('series', 'prerequisite')
                .prefetch_related('topics', 'chapters', 'resources'))

    def retrieve(self, request, *args, **kwargs):
        obj = self.get_object()
        contact = _contact(request)
        if obj.is_premium and not _can_premium(request):
            return Response(locked_preview(obj, contact))
        # Count the open, and record it in the member's viewing history.
        Teaching.objects.filter(pk=obj.pk).update(view_count=F('view_count') + 1)
        signed_in = contact is not None
        if signed_in:
            TeachingProgress.objects.update_or_create(contact=contact, teaching=obj)
        data = dict(self.get_serializer(obj).data)
        data['locked'] = False
        data['saved'] = signed_in and SavedItem.objects.filter(
            contact=contact, kind=SavedItem.Kind.TEACHING,
            object_id=obj.id).exists()
        data['prerequisite'] = (
            _prerequisite_for(obj, contact) if signed_in else None)
        data['progress'] = _progress_for(obj, contact) if signed_in else None
        return Response(data)


def _progress_for(teaching, contact):
    """Where the player resumes (designs 5.6, 5.7)."""
    row = TeachingProgress.objects.filter(
        contact=contact, teaching=teaching).first()
    if row is None:
        return None
    return {
        'percent': row.percent,
        'position_seconds': row.position_seconds,
        'completed': row.completed,
    }


def _prerequisite_for(teaching, contact):
    """The same shape as learning/continue/'s lesson prerequisite, so the
    app has one sheet for both (design 5.14)."""
    from .continue_learning_api import _clamp_percent, _prerequisite_json
    if teaching.prerequisite_id is None:
        return _prerequisite_json(teaching, set())
    row = TeachingProgress.objects.filter(
        contact=contact, teaching_id=teaching.prerequisite_id).first()
    done = bool(row and (row.completed or _clamp_percent(row.percent) >= 100))
    payload = _prerequisite_json(
        teaching, {teaching.prerequisite_id} if done else set())
    payload['prerequisite_kind'] = teaching.prerequisite.kind
    payload['prerequisite_lesson_type'] = teaching.prerequisite.lesson_type
    payload['prerequisite_duration_seconds'] = teaching.prerequisite.duration_seconds
    payload['prerequisite_status'] = (
        'completed' if done else
        'in_progress' if row and _clamp_percent(row.percent) > 0 else
        'not_started')
    return payload


class _CoursePagination(PageNumberPagination):
    page_size = 100


class SeriesListView(PremiumContextMixin, generics.ListAPIView):
    """GET /series/?category= — the course catalogue (design 5.9).

    Only courses with at least one lesson this caller may see. The
    response adds `categories`: every category with a course, with
    counts, whatever `category` filters — the app's chips. The course
    page is `courses_api.CourseDetailView`."""

    serializer_class = SeriesSerializer
    pagination_class = _CoursePagination

    def _visible_series(self):
        contact = _contact(self.request)
        return (TeachingSeries.objects.filter(is_published=True)
                .filter(teachings__in=visible_teachings(contact))
                .distinct().order_by('order', 'title'))

    def get_queryset(self):
        qs = self._visible_series()
        category = self.request.query_params.get('category')
        valid = {c for c, _ in TeachingSeries.Category.choices}
        if category in valid:
            qs = qs.filter(category=category)
        return qs

    def list(self, request, *args, **kwargs):
        response = super().list(request, *args, **kwargs)
        labels = dict(TeachingSeries.Category.choices)
        counts = {}
        # Paired with the id: DISTINCT over the category alone would
        # collapse the courses it is counting.
        for _id, value in self._visible_series().values_list(
                'id', 'category'):
            counts[value] = counts.get(value, 0) + 1
        response.data['categories'] = [
            {'value': value, 'label': labels.get(value, value),
             'count': counts[value]}
            for value, _ in TeachingSeries.Category.choices
            if value in counts]
        return response


class StartHereView(PremiumContextMixin, APIView):
    """GET /series/start-here/ — the Learn tab's "Start here" course
    (design 5.1, D-128): the flagged series, else the first recommended
    one, else null."""

    def get(self, request):
        published = TeachingSeries.objects.filter(is_published=True)
        series = (published.filter(start_here=True).first()
                  or published.filter(is_recommended=True)
                  .order_by('order', 'id').first())
        if series is None:
            return Response({'series': None})
        context = {'request': request, 'can_premium': _can_premium(request),
                   'contact': _contact(request)}
        return Response(
            {'series': SeriesSerializer(series, context=context).data})


# --- Continue Learning (design 26) ---

from rest_framework.views import APIView  # noqa: E402
from .authentication import IsStudent# noqa: E402


class TeachingProgressView(APIView):
    """POST /teachings/<slug>/progress/ {percent?, position_seconds?,
    completed?} — upsert the member's progress in a teaching."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsStudent]

    def post(self, request, slug):
        try:
            teaching = Teaching.objects.get(
                slug=slug, status=Teaching.Status.PUBLISHED)
        except Teaching.DoesNotExist:
            return Response(status=404)

        progress, _created = TeachingProgress.objects.get_or_create(
            contact=request.member, teaching=teaching)
        data = request.data
        if 'percent' in data:
            progress.percent = max(0, min(100, int(data['percent'] or 0)))
        if 'position_seconds' in data:
            progress.position_seconds = int(data['position_seconds'] or 0)
        if 'completed' in data:
            progress.completed = bool(data['completed'])
            if progress.completed:
                progress.percent = 100
        progress.save()
        if progress.completed:
            from .journey import sync_after_activity
            sync_after_activity(request.member, teaching)
        return Response({
            'percent': progress.percent,
            'completed': progress.completed,
        })


class ContinueLearningView(APIView):
    """GET /learning/continue/ — the member's Continue Learning summary:
    per-series progress cards + recently viewed (design 26)."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsStudent]

    def get(self, request):
        contact = request.member
        rows = (
            TeachingProgress.objects.filter(contact=contact)
            .select_related('teaching', 'teaching__series')
            .order_by('-last_viewed_at')
        )
        completed_ids = {r.teaching_id for r in rows if r.completed}
        # Cleared history stays out of "recently viewed" (D-127); the
        # progress above still counts.
        from .continue_learning_api import history_visible
        recent_rows = history_visible(rows)

        # Per-series cards, ordered by most recent activity in the series.
        series_cards, seen = [], set()
        for row in rows:
            series = row.teaching.series
            if series is None or series.id in seen or not series.is_published:
                continue
            seen.add(series.id)
            lessons = list(
                series.teachings.filter(status=Teaching.Status.PUBLISHED)
                .order_by('order', 'id'))
            total = len(lessons)
            done = sum(1 for lesson in lessons if lesson.id in completed_ids)
            # Resume target: the most recent non-completed lesson viewed in
            # this series, else the first not-completed lesson.
            resume = next(
                (r.teaching for r in rows
                 if r.teaching.series_id == series.id and not r.completed),
                next((l for l in lessons if l.id not in completed_ids), None),
            )
            series_cards.append({
                'slug': series.slug,
                'title': series.title,
                'author': resume.author if resume else (
                    lessons[0].author if lessons else ''),
                'percent': round(done * 100 / total) if total else 0,
                'lessons_total': total,
                'lessons_done': done,
                'current_lesson': min(done + 1, total) if total else 0,
                'resume_slug': resume.slug if resume else None,
                'cover_url': series.cover.url if series.cover else '',
            })

        recently = [{
            'slug': r.teaching.slug,
            'topic': r.teaching.topic,
            'series_title': r.teaching.series.title if r.teaching.series else None,
            'media_kind': r.teaching.media_kind,
            'duration_seconds': r.teaching.duration_seconds,
            'thumbnail_url': r.teaching.thumbnail.url if r.teaching.thumbnail else '',
            'completed': r.completed,
            'last_viewed_at': r.last_viewed_at,
        } for r in recent_rows[:10]]

        return Response({
            'active_series': len(series_cards),
            'lessons_completed': len(completed_ids),
            'series': series_cards,
            'recently_viewed': recently,
        })
