"""Delete expired location data.

Removes tracking snapshots older than SAFEHER_TRACKING_RETENTION_HOURS and location
logs and risk analyses older than SAFEHER_LOCATION_RETENTION_DAYS (including records
whose user account was deleted). Emergency alerts are safety records and are not
purged here.
"""
from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone

from tracking.models import LocationLog, RiskAnalysis, TrackingState


class Command(BaseCommand):
    help = "Delete tracking snapshots, location logs and risk analyses past their retention period."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Report what would be deleted.")

    def handle(self, *args, **options):
        now = timezone.now()
        snapshot_cutoff = now - timedelta(hours=settings.SAFEHER_TRACKING_RETENTION_HOURS)
        history_cutoff = now - timedelta(days=settings.SAFEHER_LOCATION_RETENTION_DAYS)
        targets = (
            ("tracking snapshots", TrackingState.objects.filter(updated_at__lt=snapshot_cutoff)),
            ("location logs", LocationLog.objects.filter(timestamp__lt=history_cutoff)),
            ("risk analyses", RiskAnalysis.objects.filter(analyzed_at__lt=history_cutoff)),
        )
        for label, queryset in targets:
            count = queryset.count() if options["dry_run"] else queryset.delete()[0]
            verb = "would delete" if options["dry_run"] else "deleted"
            self.stdout.write(f"{verb} {count} {label}")