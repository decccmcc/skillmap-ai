from django.contrib import admin

from .models import GapAnalysis


@admin.register(GapAnalysis)
class GapAnalysisAdmin(admin.ModelAdmin):
	list_display = ('id', 'user', 'job_title', 'status', 'match_score', 'created_at')
	list_filter = ('status', 'created_at')
	search_fields = ('job_title', 'user__username', 'user__email')
