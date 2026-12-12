from __future__ import annotations

from datetime import date, timedelta

from django.test import TestCase

from visitors.forms import OtherMillVisitorForm, OutsideVisitorForm


def form_data(**overrides):
    data = {
        "visitor_name": "Rajesh Kumar Sharma",
        "id_type": "PAN",
        "id_number": "ABCDE1234F",
        "contact_number": "9876543210",
        "date_of_birth": "1985-08-15",
        "gender": "MALE",
        "address": "12 Main Road, Bengaluru",
        "purpose_of_visit": "Contractor meeting",
        "person_to_meet": "Plant manager",
        "entry_date": date.today().isoformat(),
        "entry_time": "09:30",
        "details_verified": "on",
    }
    data.update(overrides)
    return data


class VisitorFormTests(TestCase):
    def test_valid_outside_form(self):
        form = OutsideVisitorForm(data=form_data())
        self.assertTrue(form.is_valid(), form.errors)

    def test_invalid_contact_number_rejected(self):
        form = OutsideVisitorForm(data=form_data(contact_number="12345"))
        self.assertFalse(form.is_valid())
        self.assertIn("contact_number", form.errors)

    def test_future_entry_date_rejected(self):
        future = (date.today() + timedelta(days=1)).isoformat()
        form = OutsideVisitorForm(data=form_data(entry_date=future))
        self.assertFalse(form.is_valid())
        self.assertIn("entry_date", form.errors)

    def test_name_with_digits_rejected(self):
        form = OutsideVisitorForm(data=form_data(visitor_name="Rajesh 123"))
        self.assertFalse(form.is_valid())
        self.assertIn("visitor_name", form.errors)

    def test_aadhaar_checksum_enforced(self):
        form = OutsideVisitorForm(
            data=form_data(id_type="AADHAAR", id_number="934567890128")
        )
        self.assertFalse(form.is_valid())
        self.assertIn("id_number", form.errors)

    def test_other_mill_requires_mill_name(self):
        form = OtherMillVisitorForm(data=form_data())
        self.assertFalse(form.is_valid())
        self.assertIn("mill_name", form.errors)

    def test_other_mill_valid_with_name(self):
        form = OtherMillVisitorForm(data=form_data(mill_name="North Mill"))
        self.assertTrue(form.is_valid(), form.errors)

    def test_verification_checkbox_required(self):
        data = form_data()
        data.pop("details_verified")
        form = OutsideVisitorForm(data=data)
        self.assertFalse(form.is_valid())
        self.assertIn("details_verified", form.errors)
