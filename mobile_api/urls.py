"""Mobile app API — versioned namespace mounted at /api/mobile/v1/."""
from django.urls import path

from . import views
from . import bootstrap_api
from . import legal_api
from . import content
from . import payments
from . import giving_api
from . import programs_api
from . import engagement_api
from . import groups_api
from . import volunteer_api
from . import testimonies_api
from . import practices_api
from . import activities_api
from . import continue_learning_api
from . import search_api
from . import student_home_api
from . import inspiration_detail_api
from . import live_api
from . import live_catalog_api
from . import sessions_api
from . import learn_api
from . import courses_api
from . import music_api
from . import downloads_api
from . import wallpapers_api
from . import journey_api
from . import centres_api
from . import certificates_api
from . import consultations_api
from . import guidance_api
from shop import api as shop_api
from profiles import api as profile_api
from support import api as support_api

app_name = 'mobile_api'

urlpatterns = [
    # App bootstrap — version, maintenance and session, before anything else
    path('bootstrap/', bootstrap_api.BootstrapView.as_view(), name='bootstrap'),

    # Legal documents - the foundation's own words, versioned
    path('legal/<str:kind>/', legal_api.LegalDocumentView.as_view(), name='legal_document'),

    # Auth
    path('auth/request-code/', views.RequestCodeView.as_view(), name='request_code'),
    path('auth/verify-code/', views.VerifyCodeView.as_view(), name='verify_code'),
    path('auth/refresh/', views.RefreshView.as_view(), name='refresh'),
    path('auth/me/', views.MeView.as_view(), name='me'),

    # Content — teachings (lessons) + series
    path('teachings/', content.TeachingListView.as_view(), name='teaching_list'),
    path('teachings/facets/', content.TeachingFacetsView.as_view(), name='teaching_facets'),
    path('teachings/<slug:slug>/', content.TeachingDetailView.as_view(), name='teaching_detail'),
    path('teachings/<slug:slug>/progress/', content.TeachingProgressView.as_view(), name='teaching_progress'),
    # The compact series + recently-viewed summary the home card reads.
    # The full hub lives at learning/continue/ below.
    path('learning/summary/', content.ContinueLearningView.as_view(), name='continue_learning'),
    path('series/', content.SeriesListView.as_view(), name='series_list'),
    path('series/start-here/', content.StartHereView.as_view(), name='series_start_here'),
    path('series/<slug:slug>/', courses_api.CourseDetailView.as_view(), name='series_detail'),
    path('series/<slug:slug>/progress/', courses_api.CourseProgressView.as_view(), name='series_progress'),

    # Learn — saved items (signed-in) and content languages (designs 5.5, 5.27)
    path('saved/', learn_api.SavedListView.as_view(), name='saved_list'),
    path('saved/toggle/', learn_api.SavedToggleView.as_view(), name='saved_toggle'),
    # Music & chants and playlists (designs 5.15–5.18, D-124, D-125)
    path('music/home/', music_api.MusicHomeView.as_view(), name='music_home'),
    path('music/tracks/', music_api.TrackListView.as_view(), name='track_list'),
    path('music/tracks/<int:pk>/', music_api.TrackDetailView.as_view(), name='track_detail'),
    path('music/tracks/<int:pk>/played/', music_api.TrackPlayedView.as_view(), name='track_played'),
    path('playlists/', music_api.PlaylistListView.as_view(), name='playlist_list'),
    path('playlists/mine/', music_api.MyPlaylistsView.as_view(), name='my_playlists'),
    path('playlists/<int:pk>/', music_api.PlaylistDetailView.as_view(), name='playlist_detail'),
    path('playlists/<int:pk>/items/', music_api.PlaylistItemsView.as_view(), name='playlist_items'),
    path('playlists/<int:pk>/items/order/', music_api.PlaylistReorderView.as_view(), name='playlist_reorder'),
    path('playlists/<int:pk>/items/<int:item_id>/', music_api.PlaylistItemDeleteView.as_view(), name='playlist_item_delete'),

    # Offline downloads: the re-check (D-123, D-124)
    path('downloads/check/', downloads_api.DownloadsCheckView.as_view(), name='downloads_check'),

    # Wallpapers & media kit (D-126)
    path('wallpapers/', wallpapers_api.WallpaperListView.as_view(), name='wallpaper_list'),
    path('media-kit/', wallpapers_api.MediaKitListView.as_view(), name='media_kit_list'),
    path('preferences/content-language/', learn_api.ContentLanguageView.as_view(), name='content_language'),

    # Payments — causes + Paystack donations
    path('payments/config/', payments.PaymentConfigView.as_view(), name='payment_config'),
    path('causes/', payments.CauseListView.as_view(), name='cause_list'),
    path('causes/<slug:slug>/', payments.CauseDetailView.as_view(), name='cause_detail'),
    path('donations/initialize/', payments.DonationInitializeView.as_view(), name='donation_initialize'),
    path('donations/verify/', payments.DonationVerifyView.as_view(), name='donation_verify'),
    path('donations/mine/', payments.MyDonationsView.as_view(), name='my_donations'),
    # Giving (design 18)
    # Profile & membership (design 20)
    # Settings: contact & support, about, data & privacy (design 21) and the
    # FAQ and report a problem (design 22), D-324–D-328.
    path('support/', support_api.SupportView.as_view(), name='support'),
    path('support/faq/', support_api.FaqView.as_view(), name='support_faq'),
    path('support/faq/<int:pk>/helpful/', support_api.FaqHelpfulView.as_view(),
         name='support_faq_helpful'),
    path('support/problems/', support_api.ProblemReportsView.as_view(), name='support_problems'),
    path('privacy/', support_api.PrivacyView.as_view(), name='privacy'),
    path('privacy/data-export/', support_api.DataExportView.as_view(), name='privacy_data_export'),
    path('privacy/account-deletion/', support_api.AccountDeletionView.as_view(),
         name='privacy_account_deletion'),
    path('privacy/account-deletion/cancel/', support_api.AccountDeletionCancelView.as_view(),
         name='privacy_account_deletion_cancel'),

    path('profile/', profile_api.ProfileView.as_view(), name='profile'),
    path('profile/preferences/', profile_api.PreferencesView.as_view(), name='profile_preferences'),
    path('profile/changes/', profile_api.ChangeRequestsView.as_view(), name='profile_changes'),
    path('profile/changes/<int:pk>/withdraw/', profile_api.ChangeRequestWithdrawView.as_view(),
         name='profile_change_withdraw'),
    path('profile/email/request-code/', profile_api.EmailCodeView.as_view(), name='profile_email_code'),
    path('profile/email/confirm/', profile_api.EmailConfirmView.as_view(), name='profile_email_confirm'),
    path('profile/photo/', profile_api.PhotoView.as_view(), name='profile_photo'),
    path('profile/photo/file/<str:token>/', profile_api.PhotoFileView.as_view(), name='profile_photo_file'),
    path('profile/card/', profile_api.CardView.as_view(), name='profile_card'),
    path('profile/card/reissue/', profile_api.CardReissueView.as_view(), name='profile_card_reissue'),
    path('profile/activity/', profile_api.ActivityView.as_view(), name='profile_activity'),
    path('profile/activity/<str:source>/<int:pk>/', profile_api.ActivityDetailView.as_view(),
         name='profile_activity_detail'),
    path('profile/activity/<str:source>/<int:pk>/hide/', profile_api.ActivityHideView.as_view(),
         name='profile_activity_hide'),

    # JCF Organic shop (design 19)
    path('shop/home/', shop_api.ShopHomeView.as_view(), name='shop_home'),
    path('shop/categories/', shop_api.ShopCategoriesView.as_view(), name='shop_categories'),
    path('shop/products/', shop_api.ShopProductsView.as_view(), name='shop_products'),
    path('shop/products/<slug:slug>/', shop_api.ShopProductDetailView.as_view(), name='shop_product'),
    path('shop/checkout-options/', shop_api.CheckoutOptionsView.as_view(), name='shop_checkout_options'),
    path('shop/quote/', shop_api.QuoteView.as_view(), name='shop_quote'),
    path('shop/orders/', shop_api.OrdersView.as_view(), name='shop_orders'),
    path('shop/orders/<str:reference>/', shop_api.OrderDetailView.as_view(), name='shop_order'),
    path('shop/orders/<str:reference>/pay/', shop_api.OrderPayView.as_view(), name='shop_order_pay'),
    path('shop/orders/<str:reference>/status/', shop_api.OrderStatusView.as_view(), name='shop_order_status'),
    path('shop/orders/<str:reference>/cancel/', shop_api.OrderCancelView.as_view(), name='shop_order_cancel'),
    path('shop/orders/<str:reference>/receipt.pdf', shop_api.OrderReceiptPdfView.as_view(), name='shop_order_receipt_pdf'),

    path('giving/home/', giving_api.GiveHomeView.as_view(), name='giving_home'),
    path('giving/causes/', giving_api.GiveCausesView.as_view(), name='giving_causes'),
    path('giving/causes/<slug:slug>/', giving_api.GiveCauseDetailView.as_view(), name='giving_cause'),
    path('giving/plans/', giving_api.GivePlansView.as_view(), name='giving_plans'),
    path('giving/give/', giving_api.GiveStartView.as_view(), name='giving_give'),
    path('giving/give/<str:reference>/status/', giving_api.GiveStatusView.as_view(), name='giving_give_status'),
    path('giving/receipts/<str:reference>/', giving_api.ReceiptByReferenceView.as_view(), name='giving_receipt'),
    path('giving/receipts/<str:reference>/receipt.pdf', giving_api.ReceiptByReferencePdfView.as_view(), name='giving_receipt_pdf'),
    path('giving/mine/summary/', giving_api.MySummaryView.as_view(), name='giving_summary'),
    path('giving/mine/summary/<int:year>.pdf', giving_api.MySummaryPdfView.as_view(), name='giving_summary_pdf'),
    path('giving/mine/summary/<int:year>/email/', giving_api.MySummaryEmailView.as_view(), name='giving_summary_email'),
    path('giving/mine/history/', giving_api.MyHistoryView.as_view(), name='giving_history'),
    path('giving/mine/gifts/<int:pk>/', giving_api.MyGiftView.as_view(), name='giving_gift'),
    path('giving/mine/gifts/<int:pk>/receipt.pdf', giving_api.MyGiftReceiptPdfView.as_view(), name='giving_gift_receipt_pdf'),
    path('giving/monthly/', giving_api.MonthlyView.as_view(), name='giving_monthly'),
    path('giving/monthly/<int:pk>/', giving_api.MonthlyManageView.as_view(), name='giving_monthly_manage'),
    path('giving/monthly/<int:pk>/pause/', giving_api.MonthlyPauseView.as_view(), name='giving_monthly_pause'),
    path('giving/monthly/<int:pk>/resume/', giving_api.MonthlyResumeView.as_view(), name='giving_monthly_resume'),
    path('giving/monthly/<int:pk>/cancel/', giving_api.MonthlyCancelView.as_view(), name='giving_monthly_cancel'),
    path('giving/monthly/<int:pk>/card-link/', giving_api.MonthlyCardLinkView.as_view(), name='giving_monthly_card_link'),
    path('giving/monthly/<str:reference>/status/', giving_api.MonthlyStatusView.as_view(), name='giving_monthly_status'),

    # Programs + registration
    path('programs/', programs_api.ProgramListView.as_view(), name='program_list'),
    path('programs/facets/', programs_api.ProgramFacetsView.as_view(), name='program_facets'),
    path('programs/<slug:slug>/', programs_api.ProgramDetailView.as_view(), name='program_detail'),
    path('programs/<slug:slug>/register/', programs_api.RegisterView.as_view(), name='program_register'),
    path('programs/<slug:slug>/quote/', programs_api.QuoteView.as_view(), name='program_quote'),
    path('programs/<slug:slug>/schedule/', programs_api.ScheduleView.as_view(), name='program_schedule'),
    path('programs/<slug:slug>/tiers/<int:tier_id>/waitlist/', programs_api.TierWaitlistView.as_view(),
         name='program_tier_waitlist'),
    path('registrations/mine/', programs_api.MyRegistrationsView.as_view(), name='my_registrations'),
    path('registrations/<str:reference>/initialize/', programs_api.InitializeRegistrationPaymentView.as_view(), name='registration_initialize'),
    path('registrations/<str:reference>/verify/', programs_api.VerifyRegistrationView.as_view(), name='registration_verify'),
    path('registrations/<str:reference>/status/', programs_api.RegistrationPaymentStatusView.as_view(), name='registration_payment_status'),
    path('payments/return/', programs_api.payment_return, name='payment_return'),
    path('registrations/<str:reference>/cancel/', programs_api.CancelRegistrationView.as_view(), name='registration_cancel'),
    path('registrations/<str:reference>/receipt.pdf', programs_api.RegistrationReceiptPdfView.as_view(), name='registration_receipt_pdf'),
    path('registrations/<str:reference>/', programs_api.RegistrationDetailView.as_view(), name='registration_detail'),

    # Engagement — announcements, push devices, notifications, appointments
    path('announcements/', engagement_api.AnnouncementListView.as_view(), name='announcement_list'),
    path('announcements/read-all/', engagement_api.AnnouncementReadAllView.as_view(), name='announcement_read_all'),
    path('announcements/<int:pk>/read/', engagement_api.AnnouncementReadView.as_view(), name='announcement_read'),
    path('announcements/<int:pk>/', engagement_api.AnnouncementDetailView.as_view(), name='announcement_detail'),
    path('devices/register/', engagement_api.DeviceRegisterView.as_view(), name='device_register'),
    path('devices/<str:token>/', engagement_api.DeviceUnregisterView.as_view(), name='device_unregister'),
    path('notifications/', engagement_api.NotificationListView.as_view(), name='notification_list'),
    path('notifications/unread-count/', engagement_api.NotificationUnreadCountView.as_view(), name='notification_unread_count'),
    path('notifications/<int:pk>/read/', engagement_api.NotificationReadView.as_view(), name='notification_read'),
    path('notifications/read-all/', engagement_api.NotificationReadAllView.as_view(), name='notification_read_all'),
    path('notifications/mark-unread/', engagement_api.NotificationMarkUnreadView.as_view(), name='notification_mark_unread'),
    path('notifications/preferences/', engagement_api.NotificationPreferencesView.as_view(), name='notification_preferences'),
    path('notifications/<int:pk>/', engagement_api.NotificationDetailView.as_view(), name='notification_detail'),
    path('appointments/', engagement_api.AppointmentListView.as_view(), name='appointment_list'),
    path('appointments/book/', engagement_api.AppointmentCreateView.as_view(), name='appointment_book'),

    # Consultations (design 11): slots, booking, moving, cancelling, joining
    path('consultations/', consultations_api.ConsultationListView.as_view(), name='consultation_list'),
    path('consultations/options/', consultations_api.ConsultationOptionsView.as_view(), name='consultation_options'),
    path('consultations/availability/', consultations_api.ConsultationAvailabilityView.as_view(), name='consultation_availability'),
    path('consultations/slots/', consultations_api.ConsultationSlotsView.as_view(), name='consultation_slots'),
    path('consultations/<int:pk>/', consultations_api.ConsultationDetailView.as_view(), name='consultation_detail'),
    path('consultations/<int:pk>/reschedule/', consultations_api.ConsultationRescheduleView.as_view(), name='consultation_reschedule'),
    path('consultations/<int:pk>/cancel/', consultations_api.ConsultationCancelView.as_view(), name='consultation_cancel'),
    path('consultations/<int:pk>/accept/', consultations_api.ConsultationAcceptView.as_view(), name='consultation_accept'),
    path('consultations/<int:pk>/join/', consultations_api.ConsultationJoinView.as_view(), name='consultation_join'),

    # Guidance requests (design 12): private letters to the master
    path('guidance/', guidance_api.GuidanceListView.as_view(), name='guidance_list'),
    path('guidance/options/', guidance_api.GuidanceOptionsView.as_view(), name='guidance_options'),
    path('guidance/<int:pk>/', guidance_api.GuidanceDetailView.as_view(), name='guidance_detail'),
    path('guidance/<int:pk>/read/', guidance_api.GuidanceReadView.as_view(), name='guidance_read'),
    path('guidance/<int:pk>/messages/', guidance_api.GuidanceMessageView.as_view(), name='guidance_messages'),
    path('guidance/<int:pk>/withdraw/', guidance_api.GuidanceWithdrawView.as_view(), name='guidance_withdraw'),
    path('guidance/<int:pk>/close/', guidance_api.GuidanceCloseView.as_view(), name='guidance_close'),
    path('guidance/<int:pk>/helpful/', guidance_api.GuidanceHelpfulView.as_view(), name='guidance_helpful'),

    # Daily inspiration (Home hero, design 19/22)
    path('inspiration/today/', engagement_api.InspirationTodayView.as_view(), name='inspiration_today'),
    path('inspiration/recent/', engagement_api.InspirationRecentView.as_view(), name='inspiration_recent'),
    path('inspirations/<str:identifier>/', inspiration_detail_api.InspirationDetailView.as_view(), name='inspiration_detail'),
    path('inspirations/<str:identifier>/share-data/', inspiration_detail_api.InspirationShareDataView.as_view(), name='inspiration_share_data'),
    path('inspirations/<str:identifier>/save/', inspiration_detail_api.InspirationSaveView.as_view(), name='inspiration_save'),
    path('inspirations/<str:identifier>/reflection/', inspiration_detail_api.InspirationReflectionView.as_view(), name='inspiration_reflection'),

    # Practices (design 27)
    path('practices/', practices_api.PracticeListView.as_view(), name='practice_list'),
    path('practices/<slug:slug>/', practices_api.PracticeDetailView.as_view(), name='practice_detail'),
    path('practice/summary/', practices_api.PracticeSummaryView.as_view(), name='practice_summary'),
    path('practice/log/', practices_api.PracticeLogView.as_view(), name='practice_log'),
    path('practice/logs/<int:pk>/', practices_api.PracticeLogDetailView.as_view(), name='practice_log_detail'),
    path('practice/today/', practices_api.PracticeTodayView.as_view(), name='practice_today'),
    path('practice/calendar/', practices_api.PracticeCalendarView.as_view(), name='practice_calendar'),
    path('practice/streak/', practices_api.PracticeStreakView.as_view(), name='practice_streak'),
    path('practice/stats/', practices_api.PracticeStatsView.as_view(), name='practice_stats'),
    path('practice/history/', practices_api.PracticeHistoryView.as_view(), name='practice_history'),
    path('practice/preferences/', practices_api.PracticePreferenceView.as_view(), name='practice_preferences'),

    # The InnerSpace journey & student progress (designs 6.11–6.15, 6.18)
    path('journey/', journey_api.JourneyView.as_view(), name='journey'),
    path('journey/completed/', journey_api.CompletedLevelsView.as_view(), name='journey_completed'),
    path('journey/levels/<int:module_id>/', journey_api.LevelDetailView.as_view(), name='journey_level'),
    path('journey/levels/<int:module_id>/notify/', journey_api.LevelNotifyView.as_view(), name='journey_level_notify'),
    path('student/progress/', journey_api.StudentProgressView.as_view(), name='student_progress'),

    # Certificates (designs 6.19–6.22, D-168–D-170)
    path('certificates/', certificates_api.CertificateListView.as_view(), name='certificate_list'),
    path('certificates/<str:code>/', certificates_api.CertificateDetailView.as_view(), name='certificate_detail'),
    path('certificates/<str:code>/pdf/', certificates_api.CertificatePdfView.as_view(), name='certificate_pdf'),
    path('verify/<str:code>/', certificates_api.CertificateVerifyView.as_view(), name='certificate_verify'),

    # Upcoming Activities feed (design 25)
    path('activities/upcoming/', activities_api.UpcomingActivitiesView.as_view(), name='activities_upcoming'),
    path('activities/calendar/', activities_api.ActivityCalendarView.as_view(), name='activities_calendar'),
    path('activities/reminder/', activities_api.ReminderToggleView.as_view(), name='activities_reminder'),
    path('activities/save/', activities_api.ActivitySaveToggleView.as_view(), name='activities_save'),
    path('activities/register/', activities_api.ActivityRegistrationView.as_view(), name='activities_register'),
    path('activities/<int:pk>/', activities_api.ActivityDetailView.as_view(), name='activities_detail'),
    # Events calendar (design 8.6): a centre's own page of events.
    # Centre finder (design 14).
    path('centres/', centres_api.CentreListView.as_view(), name='centre_list'),
    path('centres/<int:pk>/', centres_api.CentreDetailView.as_view(), name='centre_detail'),
    path('centres/<int:pk>/follow/', centres_api.CentreFollowView.as_view(), name='centre_follow'),
    path('centres/<int:pk>/events/', activities_api.CentreEventsView.as_view(), name='centre_events'),

    # Continue Learning hub (designs 43-47)
    path('learning/continue/', continue_learning_api.ContinueLearningView.as_view(), name='learning_continue'),
    path('learning/lessons/<int:pk>/progress/', continue_learning_api.LessonProgressView.as_view(), name='learning_lesson_progress'),
    # Viewing & listening history (design 5.23, D-124, D-127).
    path('learning/history/', continue_learning_api.HistoryListView.as_view(), name='learning_history'),
    path('learning/history/clear/', continue_learning_api.HistoryClearView.as_view(), name='learning_history_clear'),
    path('learning/history/<int:pk>/', continue_learning_api.HistoryItemView.as_view(), name='learning_history_item'),

    # Signed-in home aggregate. There was a second one at home/member/;
    # the app has two tiers now and this serves everyone who signs in.
    path('home/student/', student_home_api.StudentHomeView.as_view(), name='student_home'),

    # Live Now (design 24)
    path('events/<int:event_id>/live/', live_api.LiveEventDetailView.as_view(), name='live_detail'),
    path('events/<int:event_id>/viewer-session/', live_api.LiveViewerSessionView.as_view(), name='live_viewer_session'),
    path('events/<int:event_id>/chat/', live_api.LiveChatView.as_view(), name='live_chat'),
    path('events/<int:event_id>/chat/<int:message_id>/report/', live_api.LiveChatReportView.as_view(), name='live_chat_report'),
    path('events/<int:event_id>/chat/block/<int:contact_id>/', live_api.LiveChatBlockView.as_view(), name='live_chat_block'),
    path('events/<int:event_id>/reaction/', live_api.LiveReactionView.as_view(), name='live_reaction'),
    path('events/<int:event_id>/save/', live_api.LiveSaveView.as_view(), name='live_save'),
    # Live streaming & replays (design 9).
    # Online Q&A & meetings (design 10).
    path('sessions/', sessions_api.SessionListView.as_view(), name='sessions'),
    path('sessions/<int:pk>/', sessions_api.SessionDetailView.as_view(), name='session_detail'),
    path('sessions/<int:pk>/rsvp/', sessions_api.SessionRSVPView.as_view(), name='session_rsvp'),
    path('sessions/<int:pk>/questions/', sessions_api.SessionQuestionsView.as_view(), name='session_questions'),
    path('sessions/<int:pk>/join/', sessions_api.SessionJoinView.as_view(), name='session_join'),
    path('sessions/<int:pk>/attendance/', sessions_api.SessionAttendanceView.as_view(), name='session_attendance'),
    path('sessions/<int:pk>/recording/', sessions_api.SessionRecordingView.as_view(), name='session_recording'),
    path('questions/mine/', sessions_api.MyQuestionsView.as_view(), name='questions_mine'),
    path('questions/upvoted/', sessions_api.UpvotedQuestionsView.as_view(), name='questions_upvoted'),
    path('questions/<int:pk>/', sessions_api.QuestionDetailView.as_view(), name='question_detail'),
    path('questions/<int:pk>/vote/', sessions_api.QuestionVoteView.as_view(), name='question_vote'),
    path('live/', live_catalog_api.LiveHubView.as_view(), name='live_hub'),
    path('live/upcoming/', live_catalog_api.LiveUpcomingView.as_view(), name='live_upcoming'),
    path('live/replays/', live_catalog_api.LiveReplayLibraryView.as_view(), name='live_replays'),
    path('events/<int:event_id>/replay-progress/', live_catalog_api.LiveReplayProgressView.as_view(), name='live_replay_progress'),
    path('events/<int:event_id>/give/', live_catalog_api.LiveGiveView.as_view(), name='live_give'),
    path('events/<int:event_id>/give/<str:reference>/status/', live_catalog_api.LiveGiftStatusView.as_view(), name='live_give_status'),

    # Global search (designs 30/31)
    path('search/', search_api.GlobalSearchView.as_view(), name='search'),
    path('search/popular/', search_api.PopularSearchesView.as_view(), name='search_popular'),

    # Groups — browse + approval-gated join requests
    path('groups/', groups_api.GroupListView.as_view(), name='group_list'),
    path('groups/mine/', groups_api.MyGroupsView.as_view(), name='my_groups'),
    path('groups/<int:pk>/', groups_api.GroupDetailView.as_view(), name='group_detail'),
    path('groups/<int:pk>/join/', groups_api.JoinRequestView.as_view(), name='group_join'),
    path('groups/<int:pk>/leave/', groups_api.LeaveGroupView.as_view(), name='group_leave'),
    path('groups/<int:pk>/watch/', groups_api.WatchGroupView.as_view(), name='group_watch'),
    path('groups/<int:pk>/members/', groups_api.GroupMembersView.as_view(), name='group_members'),
    # Volunteering (design 16).
    path('volunteer/', volunteer_api.VolunteerHomeView.as_view(), name='volunteer_home'),
    path('volunteer/opportunities/', volunteer_api.OpportunityListView.as_view(), name='volunteer_opportunities'),
    path('volunteer/opportunities/<int:pk>/', volunteer_api.OpportunityDetailView.as_view(), name='volunteer_opportunity'),
    path('volunteer/opportunities/<int:pk>/signup/', volunteer_api.SignUpView.as_view(), name='volunteer_signup'),
    path('volunteer/shifts/', volunteer_api.MyShiftsView.as_view(), name='volunteer_shifts'),
    path('volunteer/shifts/<int:pk>/', volunteer_api.ShiftDetailView.as_view(), name='volunteer_shift'),
    path('volunteer/shifts/<int:pk>/cancel/', volunteer_api.CancelShiftView.as_view(), name='volunteer_shift_cancel'),
    path('volunteer/hours/', volunteer_api.HoursView.as_view(), name='volunteer_hours'),
    # Testimonies (design 17).
    path('testimonies/', testimonies_api.TestimonyListView.as_view(), name='testimonies'),
    path('testimonies/mine/', testimonies_api.MyTestimoniesView.as_view(), name='my_testimonies'),
    path('testimonies/mine/<int:pk>/', testimonies_api.MyTestimonyView.as_view(), name='my_testimony'),
    path('testimonies/mine/<int:pk>/approve-edit/', testimonies_api.ApproveEditView.as_view(), name='testimony_approve_edit'),
    path('testimonies/mine/<int:pk>/keep-original/', testimonies_api.KeepOriginalView.as_view(), name='testimony_keep_original'),
    path('testimonies/mine/<int:pk>/withdraw/', testimonies_api.WithdrawView.as_view(), name='testimony_withdraw'),
    path('testimonies/<int:pk>/', testimonies_api.TestimonyDetailView.as_view(), name='testimony_detail'),
]
