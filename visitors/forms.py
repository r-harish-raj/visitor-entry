from __future__ import annotations

import re
from datetime import date

from django import forms
from django.core.exceptions import ValidationError
from django.utils import timezone

from .models import VisitorEntry
from .validation import normalize_contact_number, normalize_id_number


class VisitorEntryForm(forms.ModelForm):
    """Common fields and validation for both visitor categories."""

    details_verified = forms.BooleanField(
        required=True,
        label="I have verified these details against the visitor's identity document.",
    )
    scan_job_id = forms.CharField(required=False, widget=forms.HiddenInput())

    class Meta:
        model = VisitorEntry
        fields = [
            "visitor_name",
            "id_type",
            "id_number",
            "contact_number",
            "date_of_birth",
            "gender",
            "address",
            "purpose_of_visit",
            "person_to_meet",
            "entry_date",
            "entry_time",
        ]
        widgets = {
            "visitor_name": forms.TextInput(
                attrs={
                    "class": "field-input",
                    "placeholder": "Full name as printed on the ID",
                    "autocomplete": "off",
                    "maxlength": "150",
                    "data-scan-field": "visitor_name",
                }
            ),
            "id_type": forms.Select(attrs={"class": "field-input", "data-scan-field": "id_type"}),
            "id_number": forms.TextInput(
                attrs={
                    "class": "field-input mono",
                    "placeholder": "Scan the ID or enter the number",
                    "autocomplete": "off",
                    "spellcheck": "false",
                    "data-scan-field": "id_number",
                }
            ),
            "contact_number": forms.TextInput(
                attrs={
                    "class": "field-input mono",
                    "placeholder": "10-digit mobile number",
                    "inputmode": "numeric",
                    "autocomplete": "off",
                }
            ),
            "date_of_birth": forms.DateInput(
                attrs={"class": "field-input", "type": "date", "data-scan-field": "date_of_birth"}
            ),
            "gender": forms.Select(attrs={"class": "field-input", "data-scan-field": "gender"}),
            "address": forms.Textarea(
                attrs={
                    "class": "field-input field-textarea",
                    "rows": "3",
                    "placeholder": "Address as printed on the ID (optional)",
                    "data-scan-field": "address",
                }
            ),
            "purpose_of_visit": forms.TextInput(
                attrs={
                    "class": "field-input",
                    "placeholder": "e.g. Contractor meeting, material delivery",
                    "maxlength": "255",
                }
            ),
            "person_to_meet": forms.TextInput(
                attrs={
                    "class": "field-input",
                    "placeholder": "Name or department of the person being visited",
                    "maxlength": "150",
                }
            ),
            "entry_date": forms.DateInput(
                attrs={"class": "field-input", "type": "date"}
            ),
            "entry_time": forms.TimeInput(
                attrs={"class": "field-input", "type": "time"}
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        id_type_choices = [("", "Select ID type")] + [
            choice for choice in VisitorEntry.IdType.choices
        ]
        self.fields["id_type"].choices = id_type_choices
        gender_choices = [("", "Not specified")] + list(VisitorEntry.Gender.choices)
        self.fields["gender"].choices = gender_choices
        self.fields["date_of_birth"].required = False
        self.fields["gender"].required = False
        self.fields["address"].required = False
        self.fields["id_number"].required = True
        self.fields["contact_number"].required = True
        self.fields["entry_date"].required = True
        self.fields["entry_time"].required = True

        if not self.is_bound:
            self.initial.setdefault("entry_date", timezone.localdate())
            self.initial.setdefault(
                "entry_time", timezone.localtime().time().replace(second=0, microsecond=0)
            )

    def clean_visitor_name(self):
        value = re.sub(r"\s+", " ", (self.cleaned_data.get("visitor_name") or "")).strip()
        if len(value) < 2:
            raise ValidationError("Enter the visitor's full name.")
        if any(char.isdigit() for char in value):
            raise ValidationError("Visitor name cannot contain digits.")
        if not re.fullmatch(r"[A-Za-z\u0900-\u097F .'\-]+", value):
            raise ValidationError("Visitor name contains invalid characters.")
        if not re.search(r"[A-Za-z\u0900-\u097F]{2}", value):
            raise ValidationError("Enter a valid visitor name.")
        return value

    def clean_id_number(self):
        raw = (self.cleaned_data.get("id_number") or "").strip()
        id_type = self.cleaned_data.get("id_type")
        if not id_type:
            raise ValidationError("Select the ID type first.")
        try:
            return normalize_id_number(raw, id_type, strict=True)
        except ValidationError as exc:
            raise ValidationError(exc.messages) from exc

    def clean_contact_number(self):
        try:
            return normalize_contact_number(self.cleaned_data.get("contact_number") or "")
        except ValidationError as exc:
            raise ValidationError(exc.messages) from exc

    def clean_date_of_birth(self):
        value = self.cleaned_data.get("date_of_birth")
        if not value:
            return None
        if value > date.today():
            raise ValidationError("Date of birth cannot be in the future.")
        age = date.today().year - value.year - (
            (date.today().month, date.today().day) < (value.month, value.day)
        )
        if age < 0 or age > 120:
            raise ValidationError("Date of birth is outside the accepted range.")
        return value

    def clean_address(self):
        return re.sub(r"[ \t]+", " ", (self.cleaned_data.get("address") or "")).strip()[:500]

    def clean_purpose_of_visit(self):
        value = re.sub(r"\s+", " ", (self.cleaned_data.get("purpose_of_visit") or "")).strip()
        if len(value) < 3:
            raise ValidationError("Enter the purpose of visit.")
        return value

    def clean_person_to_meet(self):
        value = re.sub(r"\s+", " ", (self.cleaned_data.get("person_to_meet") or "")).strip()
        if len(value) < 2:
            raise ValidationError("Enter the person or department to meet.")
        return value

    def clean_entry_date(self):
        value = self.cleaned_data.get("entry_date")
        if not value:
            raise ValidationError("Entry date is required.")
        if value > timezone.localdate():
            raise ValidationError("Entry date cannot be in the future.")
        return value

    def clean_entry_time(self):
        value = self.cleaned_data.get("entry_time")
        if not value:
            raise ValidationError("Entry time is required.")
        return value.replace(second=0, microsecond=0)

    def clean(self):
        cleaned = super().clean()
        if self.instance.visitor_type == VisitorEntry.VisitorType.OUTSIDE:
            cleaned["mill_name"] = ""
        return cleaned


class OutsideVisitorForm(VisitorEntryForm):
    """Outside visitor entry. Mill name is not part of this category."""


class OtherMillVisitorForm(VisitorEntryForm):
    class Meta(VisitorEntryForm.Meta):
        fields = ["mill_name"] + list(VisitorEntryForm.Meta.fields)
        widgets = {
            **VisitorEntryForm.Meta.widgets,
            "mill_name": forms.TextInput(
                attrs={
                    "class": "field-input",
                    "placeholder": "Name of the mill the visitor is arriving from",
                    "maxlength": "150",
                    "autocomplete": "off",
                }
            ),
        }

    def clean_mill_name(self):
        value = re.sub(r"\s+", " ", (self.cleaned_data.get("mill_name") or "")).strip()
        if len(value) < 2:
            raise ValidationError("Mill name is required for visitors from other mills.")
        return value
