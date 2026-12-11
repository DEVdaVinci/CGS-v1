from django.contrib import admin
from django.urls import path

from cgs.accounts import views as sessions
from cgs.worlds.wiki_views import WikiRetentionRepairView, WikiRetentionRepairHistoryView
from cgs.worlds.wiki_property_modifier_history import WikiPropertyModifierHistoryView
from cgs.worlds.wiki_unit_views import WikiActorOrderedRateView, WikiOrderedRateReviewView, WikiUnitHistoryView
from cgs.web import world_library
from cgs.worlds import views as worlds
from cgs.worlds.draft_views import DraftEditsView, DraftRecordView, DraftView
from cgs.worlds.wiki_views import (
    WikiAssociationReviewView,
    WikiSavedEvaluationView,
    WikiOperationalRepairPreviewView,
    WikiOperationalRepairHistoryView,
    WikiChangeView, WikiGrantRepairView, WikiHomeView, WikiMapImageView, WikiMapUploadView, WikiRulePreviewView, WikiActorPreviewView, WikiStateAssessmentView, WikiPositionLessonDisclosureView, WikiActorPositionLessonView, WikiHistoryEvidenceView, WikiGrantTemporalProofView, WikiWorkingHistoryView, WikiAuthorityEvidenceView, WikiAuthorityCatalogView, WikiResponseTemporalHistoryView, WikiResponsePreviewKeyView,
    WikiEventDiscoveryView, WikiResponsePreviewView, WikiResponseHistoryView, WikiGrantHistoryView, WikiOperationalHistoryView, WikiRuleRevisionView, WikiRuleWorkView, WikiPreviewResultView, WikiSearchView, WikiView, WikiArtifactKnowledgeView, WikiGrantDisclosureView,
)


urlpatterns = [
    path("", world_library, name="world-library"),
    path("worlds/<uuid:world_id>/", world_library, name="world-overview"),
    path("worlds/<uuid:world_id>/draft/", world_library, name="world-editor"),
    path("worlds/<uuid:world_id>/wiki/", world_library, name="world-wiki"),
    path("admin/", admin.site.urls),
    path("api/v1/session", sessions.SessionView.as_view(), name="session"),
    path("api/v1/session/login", sessions.LoginView.as_view(), name="login"),
    path("api/v1/session/logout", sessions.LogoutView.as_view(), name="logout"),
    path("api/v1/worlds", worlds.WorldListView.as_view(), name="worlds"),
    path("api/v1/worlds/<str:world_id>", worlds.WorldDetailView.as_view(), name="world"),
    path("api/v1/worlds/<str:world_id>/draft", DraftView.as_view(), name="draft"),
    path("api/v1/worlds/<str:world_id>/draft/edits", DraftEditsView.as_view(), name="draft-edits"),
    path("api/v1/worlds/<str:world_id>/draft/entries/<str:entry_id>", DraftView.as_view(), name="draft-entry"),
    path(
        "api/v1/worlds/<str:world_id>/draft/<str:draft_id>/revisions/<str:revision>/records/"
        "<str:collection>/<str:record_id>", DraftRecordView.as_view(), name="draft-record",
    ),
    path("api/v1/worlds/<str:world_id>/wiki", WikiView.as_view(), name="wiki"),
    path("api/v1/worlds/<str:world_id>/wiki/search", WikiSearchView.as_view(), name="wiki-search"),
    path("api/v1/worlds/<str:world_id>/wiki/home", WikiHomeView.as_view(), name="wiki-home"),
    path("api/v1/worlds/<str:world_id>/wiki/timeline", WikiView.as_view(), {"timeline": True}, name="wiki-timeline"),
    path("api/v1/worlds/<str:world_id>/wiki/entries/<str:entry_id>", WikiView.as_view(), name="wiki-entry"),
    path("api/v1/worlds/<str:world_id>/wiki/changes", WikiChangeView.as_view(), name="wiki-change"),
    path("api/v1/worlds/<str:world_id>/wiki/state-assessments", WikiStateAssessmentView.as_view(), name="wiki-state-assessment"),
    path("api/v1/worlds/<str:world_id>/wiki/state-assessments/position-disclosure", WikiPositionLessonDisclosureView.as_view(), name="wiki-position-lesson-disclosure"),
    path("api/v1/worlds/<str:world_id>/wiki/actor-position-lessons/<str:actor_id>/<str:lesson_id>", WikiActorPositionLessonView.as_view(), name="wiki-actor-position-lesson"),
    path("api/v1/worlds/<str:world_id>/wiki/history-evidence", WikiHistoryEvidenceView.as_view(), name="wiki-history-evidence"),
    path("api/v1/worlds/<str:world_id>/wiki/grant-temporal-proofs/<str:proof_id>", WikiGrantTemporalProofView.as_view(), name="wiki-grant-temporal-proof"),
    path("api/v1/worlds/<str:world_id>/wiki/rule-work/<str:work_id>", WikiRuleWorkView.as_view(), name="wiki-rule-work"),
    path("api/v1/worlds/<str:world_id>/wiki/rule-work/<str:work_id>/preview", WikiPreviewResultView.as_view(), name="wiki-preview-result"),
    path("api/v1/worlds/<str:world_id>/wiki/rule-work/<str:work_id>/authority-evidence", WikiAuthorityEvidenceView.as_view(), name="wiki-authority-evidence"),
    path("api/v1/worlds/<str:world_id>/wiki/authority-preview-keys/<str:request_key>/evidence", WikiAuthorityEvidenceView.as_view(), name="wiki-authority-evidence-key"),
    path("api/v1/worlds/<str:world_id>/wiki/operational-findings/<str:evaluation_id>/authority-evidence", WikiAuthorityEvidenceView.as_view(), name="wiki-authority-finding-evidence"),
    path("api/v1/worlds/<str:world_id>/wiki/authority-definitions", WikiAuthorityCatalogView.as_view(), name="wiki-authority-catalog"),
    path("api/v1/worlds/<str:world_id>/wiki/authority-definition-families/<str:family_id>/revisions", WikiAuthorityCatalogView.as_view(), name="wiki-authority-revisions"),
    path("api/v1/worlds/<str:world_id>/wiki/preview-histories/<str:capture_id>", WikiWorkingHistoryView.as_view(), name="wiki-working-history"),
    path("api/v1/worlds/<str:world_id>/wiki/response-preview-histories/<str:capture_id>", WikiResponseTemporalHistoryView.as_view(), name="wiki-response-preview-history"),
    path("api/v1/worlds/<str:world_id>/wiki/response-temporal-proofs/<str:capture_id>", WikiResponseTemporalHistoryView.as_view(), {"published": True}, name="wiki-response-temporal-proof"),
    path("api/v1/worlds/<str:world_id>/wiki/response-preview-keys/<str:request_key>", WikiResponsePreviewKeyView.as_view(), name="wiki-response-preview-key"),
    path("api/v1/worlds/<str:world_id>/wiki/evaluations/preview", WikiRulePreviewView.as_view(), name="wiki-rule-preview"),
    path("api/v1/worlds/<str:world_id>/wiki/actor-previews", WikiActorPreviewView.as_view(), name="wiki-actor-preview"),
    path("api/v1/worlds/<str:world_id>/wiki/artifact-disclosures", WikiGrantDisclosureView.as_view(), name="wiki-artifact-disclosure"),
    path("api/v1/worlds/<str:world_id>/wiki/entries/<str:entry_id>/artifact-knowledge", WikiArtifactKnowledgeView.as_view(), name="wiki-artifact-knowledge"),
    path("api/v1/worlds/<str:world_id>/wiki/responses/preview", WikiResponsePreviewView.as_view(), name="wiki-response-preview"),
    path("api/v1/worlds/<str:world_id>/wiki/entries/<str:entry_id>/response-history", WikiResponseHistoryView.as_view(), name="wiki-response-history"),
    path("api/v1/worlds/<str:world_id>/wiki/entries/<str:entry_id>/modifier-history", WikiPropertyModifierHistoryView.as_view(), name="wiki-modifier-history"),
    path("api/v1/worlds/<str:world_id>/wiki/entries/<str:entry_id>/unit-history", WikiUnitHistoryView.as_view(), name="wiki-unit-history"),
    path("api/v1/worlds/<str:world_id>/wiki/entries/<str:entry_id>/ordered-rate-review", WikiOrderedRateReviewView.as_view(), name="wiki-ordered-rate-review"),
    path("api/v1/worlds/<str:world_id>/wiki/entries/<str:entry_id>/ordered-rate-check", WikiActorOrderedRateView.as_view(), name="wiki-ordered-rate-check"),
    path("api/v1/worlds/<str:world_id>/wiki/entries/<str:entry_id>/operational-history", WikiOperationalHistoryView.as_view(), name="wiki-operational-history"),
    path("api/v1/worlds/<str:world_id>/wiki/grants/<str:grant_id>/history", WikiGrantHistoryView.as_view(), name="wiki-grant-history"),
    path("api/v1/worlds/<str:world_id>/wiki/events/<str:event_id>/rules", WikiEventDiscoveryView.as_view(), name="wiki-event-discovery"),
    path("api/v1/worlds/<str:world_id>/wiki/association-reviews/<str:review_id>", WikiAssociationReviewView.as_view(), name="wiki-association-review"),
    path("api/v1/worlds/<str:world_id>/wiki/evaluations/<str:evaluation_id>", WikiSavedEvaluationView.as_view(), name="wiki-saved-evaluation"),
    path("api/v1/worlds/<str:world_id>/wiki/evaluations/<str:evaluation_id>/repair-preview",
         WikiOperationalRepairPreviewView.as_view(), name="wiki-operational-repair-preview"),
    path("api/v1/worlds/<str:world_id>/wiki/evaluations/<str:evaluation_id>/repair-history",
         WikiOperationalRepairHistoryView.as_view(), name="wiki-operational-repair-history"),
    path("api/v1/worlds/<str:world_id>/wiki/grant-evaluations/<str:evaluation_id>/repairs",
         WikiGrantRepairView.as_view(), name="wiki-grant-repairs"),
    path("api/v1/worlds/<str:world_id>/wiki/retention-evaluations/<str:evaluation_id>/repairs",
         WikiRetentionRepairView.as_view(), name="wiki-retention-repairs"),
    path("api/v1/worlds/<str:world_id>/wiki/grants/<str:grant_id>/retention-repairs",
         WikiRetentionRepairHistoryView.as_view(), name="wiki-retention-repair-history"),
    path("api/v1/worlds/<str:world_id>/wiki/definitions/revisions/<str:revision_id>",
         WikiRuleRevisionView.as_view(), name="wiki-rule-revision"),
    path("api/v1/worlds/<str:world_id>/wiki/definitions/<str:family_id>/revisions/<str:revision_id>",
         WikiRuleRevisionView.as_view(), name="wiki-rule-family-revision"),
    path("api/v1/worlds/<str:world_id>/wiki/maps/uploads", WikiMapUploadView.as_view(), name="wiki-map-upload"),
    path("api/v1/worlds/<str:world_id>/wiki/maps/<str:map_id>/image", WikiMapImageView.as_view(), name="wiki-map-image"),
]
