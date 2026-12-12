from django.contrib import admin
from django.urls import reverse
from django.utils.html import format_html

from .models import MillDetails, ScannedDocument, VisitorEntry


@admin.register(VisitorEntry)
class VisitorEntryAdmin(admin.ModelAdmin):
    list_display = (
        "entry_id",
        "visitor_name",
        "visitor_type",
        "masked_id",
        "entry_date",
        "entry_time",
        "ocr_status",
        "created_at",
    )
    list_filter = ("visitor_type", "ocr_status", "entry_date", "id_type")
    search_fields = ("entry_id", "visitor_name", "mill_name", "person_to_meet")
    date_hierarchy = "entry_date"
    readonly_fields = ("entry_id", "created_at")
    ordering = ("-created_at",)
    fieldsets = (
        ("Record", {"fields": ("entry_id", "visitor_type", "created_at")}),
        (
            "Visitor identity",
            {"fields": ("visitor_name", "id_type", "id_number", "date_of_birth", "gender", "address")},
        ),
        ("Contact and visit", {"fields": ("contact_number", "mill_name", "purpose_of_visit", "person_to_meet")}),
        ("Gate entry", {"fields": ("entry_date", "entry_time", "ocr_status")}),
    )

    @admin.display(description="ID number (masked)")
    def masked_id(self, obj):
        return obj.masked_id_number or "—"


@admin.register(ScannedDocument)
class ScannedDocumentAdmin(admin.ModelAdmin):
    list_display = (
        "scan_id",
        "visitor",
        "document_type",
        "scan_status",
        "scanned_at",
        "file_link",
    )
    list_filter = ("scan_status", "document_type", "scanned_at")
    search_fields = ("scan_id", "visitor__entry_id", "visitor__visitor_name")
    readonly_fields = ("scan_id", "visitor", "document_type", "scanned_file", "scan_status", "scanned_at")
    fields = ("scan_id", "visitor", "document_type", "scan_status", "scanned_at", "file_link")

    @admin.display(description="Stored image")
    def file_link(self, obj):
        if not obj.scanned_file:
            return "Not retained"
        url = reverse("scanned_document_file", args=[obj.pk])
        return format_html('<a href="{}" target="_blank" rel="noopener">Open image</a>', url)


@admin.register(MillDetails)
class MillDetailsAdmin(admin.ModelAdmin):
    list_display = ("mill_id", "mill_name", "location", "contact_number")
    search_fields = ("mill_id", "mill_name", "location")
    readonly_fields = ("mill_id", "created_at")
