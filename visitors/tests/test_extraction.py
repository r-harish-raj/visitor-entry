from __future__ import annotations

from django.test import SimpleTestCase

from visitors.services.extraction import extract_identity_fields
from visitors.verhoeff import verhoeff_checksum


class ExtractionTests(SimpleTestCase):
    def test_aadhaar_fields_are_mapped_without_invention(self):
        base = "93456789012"
        aadhaar = base + verhoeff_checksum(base)
        text = f"""GOVERNMENT OF INDIA
RAJESH KUMAR SHARMA
DOB: 15/08/1985
Male
{aadhaar[:4]} {aadhaar[4:8]} {aadhaar[8:]}
Address:
S/O Ramesh Kumar Sharma
12 Main Road, Jayanagar
Bengaluru, Karnataka - 560041
"""
        result = extract_identity_fields(text)
        fields = result["fields"]
        self.assertEqual(result["document_type"], "AADHAAR")
        self.assertEqual(fields["visitor_name"], "Rajesh Kumar Sharma")
        self.assertEqual(fields["id_number"], aadhaar)
        self.assertEqual(fields["date_of_birth"], "1985-08-15")
        self.assertEqual(fields["gender"], "MALE")
        self.assertIn("Main Road", fields["address"])

    def test_pan_extraction(self):
        text = """INCOME TAX DEPARTMENT
GOVT. OF INDIA
RAJESH KUMAR SHARMA
FATHER'S NAME: RAMESH KUMAR SHARMA
DATE OF BIRTH: 15/08/1985
ABCDE1234F
"""
        result = extract_identity_fields(text)
        self.assertEqual(result["document_type"], "PAN")
        self.assertEqual(result["fields"]["id_number"], "ABCDE1234F")
        self.assertEqual(result["fields"]["visitor_name"], "Rajesh Kumar Sharma")
        self.assertEqual(result["fields"]["date_of_birth"], "1985-08-15")

    def test_voter_id_extraction(self):
        text = """ELECTION COMMISSION OF INDIA
ELECTOR'S NAME: RAJESH KUMAR SHARMA
FATHER'S NAME: RAMESH KUMAR SHARMA
GENDER: MALE
AGE: 40
ADDRESS: 12 MAIN ROAD
JAYANAGAR
BENGALURU KARNATAKA 560041
EPIC NO: ABC1234567
"""
        result = extract_identity_fields(text)
        self.assertEqual(result["document_type"], "VOTER_ID")
        self.assertEqual(result["fields"]["id_number"], "ABC1234567")
        self.assertEqual(result["fields"]["gender"], "MALE")
        self.assertIn("JAYANAGAR", result["fields"]["address"])

    def test_missing_fields_are_blank_not_fabricated(self):
        result = extract_identity_fields("### /// === ___\n@@@ 000 ***")
        fields = result["fields"]
        self.assertEqual(fields["visitor_name"], "")
        self.assertEqual(fields["id_number"], "")
        self.assertEqual(fields["date_of_birth"], "")
        self.assertEqual(fields["address"], "")

    def test_date_of_birth_is_validated_and_normalised(self):
        result = extract_identity_fields("NAME: TEST VISITOR\nDOB: 31/02/1990\n")
        self.assertEqual(result["fields"]["date_of_birth"], "")
