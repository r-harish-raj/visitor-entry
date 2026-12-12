from __future__ import annotations

from datetime import date

from django.core.exceptions import ValidationError
from django.db import connection
from django.test import TestCase

from visitors.models import ScannedDocument, VisitorEntry


def make_entry(**overrides):
    data = {
        "visitor_type": VisitorEntry.VisitorType.OUTSIDE,
        "visitor_name": "Test Visitor",
        "id_type": VisitorEntry.IdType.PAN,
        "id_number": "ABCDE1234F",
        "contact_number": "9876543210",
        "purpose_of_visit": "Contractor meeting",
        "person_to_meet": "Plant manager",
        "entry_date": date.today(),
    }
    data.update(overrides)
    return VisitorEntry.objects.create(**data)


class VisitorEntryModelTests(TestCase):
    def test_entry_ids_are_sequential_per_day(self):
        first = make_entry()
        second = make_entry(visitor_name="Second Visitor")
        self.assertRegex(first.entry_id, r"^MG-\d{8}-0001$")
        self.assertRegex(second.entry_id, r"^MG-\d{8}-0002$")

    def test_identity_fields_are_encrypted_at_rest(self):
        entry = make_entry(id_number="ABCDE1234F", contact_number="9876543210")
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT id_number, contact_number FROM visitors_visitorentry WHERE id = %s",
                [entry.id],
            )
            stored_id, stored_contact = cursor.fetchone()
        self.assertNotIn("ABCDE1234F", stored_id)
        self.assertNotIn("9876543210", stored_contact)
        refreshed = VisitorEntry.objects.get(pk=entry.pk)
        self.assertEqual(refreshed.id_number, "ABCDE1234F")
        self.assertEqual(refreshed.contact_number, "9876543210")

    def test_masked_id_number_hides_identity(self):
        entry = make_entry(id_number="ABCDE1234F")
        self.assertEqual(entry.masked_id_number, "XXXXX1234X")
        self.assertNotIn("ABCDE1234F", entry.masked_id_number)

    def test_other_mill_requires_mill_name(self):
        entry = make_entry(
            visitor_type=VisitorEntry.VisitorType.OTHER_MILL,
            mill_name="",
        )
        with self.assertRaises(ValidationError):
            entry.full_clean()

    def test_outside_entry_clears_mill_name(self):
        entry = make_entry(mill_name="Some Mill")
        entry.full_clean()
        self.assertEqual(entry.mill_name, "")

    def test_scanned_document_links_to_visitor(self):
        entry = make_entry()
        document = ScannedDocument.objects.create(
            scan_id="a" * 32,
            visitor=entry,
            scan_status=ScannedDocument.ScanStatus.SUCCESS,
        )
        self.assertEqual(entry.scanned_documents.get(), document)
