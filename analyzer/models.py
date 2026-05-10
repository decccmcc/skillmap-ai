from django.db import models
from django.contrib.auth import get_user_model


User = get_user_model()


class GapAnalysis(models.Model):
    STATUS = [('pending', 'Pending'), ('complete', 'Complete'), ('failed', 'Failed')]
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='analyses', null=True, blank=True)
    cv_text = models.TextField()
    jd_text = models.TextField()
    job_title = models.CharField(max_length=200, blank=True)
    status = models.CharField(max_length=20, choices=STATUS, default='pending')
    result = models.JSONField(null=True, blank=True)
    match_score = models.IntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.job_title or 'Analysis'} — {self.status}"
