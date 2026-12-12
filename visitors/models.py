from __future__ import annotations

import logging

from django.core.exceptions import ValidationError
from django.db import IntegrityError, models, transaction
from django.db.models.signals import post_delete
from django.utils import timezone

from core.fields import EncryptedCharField, EncryptedTextField

from .validation import mask_identifier

logger = logging.getLogger(__name__)


def default_entry_time():
    return timezone.localtime().time().replace(microsecond=0)


def scan_upload_path(instance, filename):
    today = timezone.localdate()
    extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else "png"
    return f"private_scans/{today:%Y/%m}/{instance.scan_id}.{extension}"


class VisitorEntry(models.Model):
    class VisitorType(models.TextChoices):
        OUTSIDE = "OUTSIDE", "Outside Visitor"
        OTHER_MILL = "OTHER_MILL", "Other Mill Visitor"

    class IdType(models.TextChoices):
        AADHAAR = "AADHAAR", "Aadhaar Card"
        PAN = "PAN", "PAN Card"
        VOTER_ID = "VOTER_ID", "Voter ID (EPIC)"
        DRIVING_LICENCE = "DRIVING_LICENCE", "Driving Licence"
        PASSPORT = "PASSPORT", "Passport"
        OTHER = "OTHER", "Other Government ID"

    class Gender(models.TextChoices):
        MALE = "MALE", "Male"
        FEMALE = "FEMALE", "Female"
        TRANSGENDER = "TRANSGENDER", "Transgender"
        OTHER = "OTHER", "Other"

    class OCRStatus(models.TextChoices):
        NOT_SCANNED = "NOT_SCANNED", "Not scanned"
        SUCCESS = "SUCCESS", "OCR successful"
        PARTIAL = "PARTIAL", "Partially extracted"
        FAILED = "FAILED", "OCR failed"

    entry_id = models.CharField(max_length=24, unique=True, editable=False)
    visitor_type = models.CharField(max_length=20, choices=VisitorType.choices)
    visitor_name = models.CharField(max_length=150, db_index=True)
    id_type = models.CharField(
        max_length=30, choices=IdType.choices, default=IdType.OTHER
    )
    id_number = EncryptedCharField(max_length=512, blank=True)
    contact_number = EncryptedCharField(max_length=255, blank=True)
    date_of_birth = models.DateField(null=True, blank=True)
    gender = models.CharField(max_length=20, choices=Gender.choices, blank=True)
    address = EncryptedTextField(blank=True)
    mill_name = models.CharField(max_length=150, blank=True)
    purpose_of_visit = models.CharField(max_length=255)
    person_to_meet = models.CharField(max_length=150)
    entry_date = models.DateField(default=timezone.localdate, db_index=True)
    entry_time = models.TimeField(default=default_entry_time)
    ocr_status = models.CharField(
        max_length=20, choices=OCRStatus.choices, default=OCRStatus.NOT_SCANNED
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["visitor_type", "created_at"]),
            models.Index(fields=["entry_date", "entry_time"]),
        ]
        verbose_name = "Visitor entry"
        verbose_name_plural = "Visitor entries"

    def __str__(self):
        return f"{self.entry_id} — {self.visitor_name}"

    @property
    def masked_id_number(self) -> str:
        return mask_identifier(self.id_number or "")

    @property
    def visitor_type_label(self) -> str:
        return self.get_visitor_type_display()

    @property
    def id_type_label(self) -> str:
        return self.get_id_type_display()

    def clean(self):
        super().clean()
        if self.visitor_type == self.VisitorType.OTHER_MILL and not (self.mill_name or "").strip():
            raise ValidationError({"mill_name": "Mill name is required for other mill visitors."})
        if self.visitor_type == self.VisitorType.OUTSIDE:
            self.mill_name = ""
        if self.entry_date and self.entry_date > timezone.localdate():
            raise ValidationError({"entry_date": "Entry date cannot be in the future."})

    @classmethod
    def _next_entry_id(cls, entry_date) -> str:
        prefix = f"MG-{entry_date:%Y%m%d}-"
        last = (
            cls.objects.filter(entry_id__startswith=prefix)
            .order_by("-entry_id")
            .values_list("entry_id", flat=True)
            .first()
        )
        sequence = 1
        if last:
            try:
                sequence = int(last.rsplit("-", 1)[1]) + 1
            except (IndexError, ValueError):
                sequence = 1
        return f"{prefix}{sequence:04d}"

    def save(self, *args, **kwargs):
        if self.entry_id:
            return super().save(*args, **kwargs)

        # The unique constraint is the final guard. Retry a few times in case
        # two gate operators save at exactly the same moment.
        last_error = None
        for _ in range(8):
            self.entry_id = self._next_entry_id(self.entry_date or timezone.localdate())
            try:
                with transaction.atomic():
                    return super().save(*args, **kwargs)
            except IntegrityError as exc:
                last_error = exc
                if "entry_id" not in str(exc).lower():
                    raise
                self.entry_id = ""
                logger.warning("Entry ID collision; retrying allocation")
        raise IntegrityError("Could not allocate a unique visitor entry ID.") from last_error


class ScannedDocument(models.Model):
    class ScanStatus(models.TextChoices):
        SUCCESS = "SUCCESS", "Scan acquired"
        FAILED = "FAILED", "Scan failed"
        CANCELLED = "CANCELLED", "Scan cancelled"

    scan_id = models.CharField(max_length=100, unique=True)
    visitor = models.ForeignKey(
        VisitorEntry,
        on_delete=models.CASCADE,
        related_name="scanned_documents",
        null=True,
        blank=True,
    )
    document_type = models.CharField(
        max_length=30, choices=VisitorEntry.IdType.choices, default=VisitorEntry.IdType.OTHER
    )
    scanned_file = models.FileField(
        upload_to=scan_upload_path, blank=True, null=True
    )
    scan_status = models.CharField(
        max_length=20, choices=ScanStatus.choices, default=ScanStatus.SUCCESS
    )
    scanned_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-scanned_at"]
        verbose_name = "Scanned document"
        verbose_name_plural = "Scanned documents"

    def __str__(self):
        return f"{self.scan_id} ({self.get_scan_status_display()})"


class MillDetails(models.Model):
    mill_id = models.CharField(max_length=20, unique=True, editable=False)
    mill_name = models.CharField(max_length=150, unique=True)
    location = models.CharField(max_length=200, blank=True)
    contact_number = models.CharField(max_length=30, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["mill_name"]
        verbose_name = "Mill"
        verbose_name_plural = "Mill details"

    def __str__(self):
        return self.mill_name

    def save(self, *args, **kwargs):
        if not self.mill_id:
            last = (
                type(self)
                .objects.filter(mill_id__startswith="MILL-")
                .order_by("-mill_id")
                .values_list("mill_id", flat=True)
                .first()
            )
            sequence = 1
            if last:
                try:
                    sequence = int(last.rsplit("-", 1)[1]) + 1
                except (IndexError, ValueError):
                    sequence = 1
            self.mill_id = f"MILL-{sequence:04d}"
        return super().save(*args, **kwargs)


def _delete_scanned_file(sender, instance, **kwargs):
    if instance.scanned_file:
        instance.scanned_file.delete(save=False)


post_delete.connect(_delete_scanned_file, sender=ScannedDocument)
