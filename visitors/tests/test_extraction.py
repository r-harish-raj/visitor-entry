from __future__ import annotations

from django.test import SimpleTestCase

from visitors.services.extraction import extract_identity_fields, parse_date_string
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

    def test_split_digits_never_become_a_different_date(self):
        for text in ("27/1 1/1992", "2 7/11/1992", "2 7 NOV 1992", "1992/1 1/27"):
            with self.subTest(text=text):
                self.assertIsNone(parse_date_string(text))
        for text in ("27/11/1992", "27 / 11 / 1992", "27-11-1992", "4821 27/11/1992", "1992-11-27"):
            with self.subTest(text=text):
                self.assertEqual(parse_date_string(text).isoformat(), "1992-11-27")
        result = extract_identity_fields("GOVERNMENT OF INDIA\nMeena Iyer\nDOB: 27/1 1/1992\nFemale")
        self.assertEqual(result["fields"]["date_of_birth"], "")

    def test_date_of_birth_is_validated_and_normalised(self):
        result = extract_identity_fields("NAME: TEST VISITOR\nDOB: 31/02/1990\n")
        self.assertEqual(result["fields"]["date_of_birth"], "")

    def test_card_edges_and_speckle_are_not_part_of_the_name(self):
        for printed in ("| Meena Lakshmi Iyer", "Meena Lakshmi Iyer |", "Meena Lakshmi lyer p"):
            with self.subTest(printed=printed):
                fields = extract_identity_fields(
                    f"Aadhaar\n{printed}\nDOB: 27/11/1992\nFemale"
                )["fields"]
                self.assertEqual(fields["visitor_name"], "Meena Lakshmi Iyer")

    def test_background_words_are_not_taken_as_a_name(self):
        fields = extract_identity_fields("NOTICE BOARD\nSAFETY FIRST")["fields"]
        self.assertEqual(fields["visitor_name"], "")

    def test_virtual_id_is_never_used_as_the_aadhaar_number(self):
        base = "93456789012"
        vid_start = base + verhoeff_checksum(base)  # Passes the checksum by itself.
        grouped = " ".join([vid_start[:4], vid_start[4:8], vid_start[8:], "4321"])
        for line in (f"VID : {grouped}", grouped):
            with self.subTest(line=line):
                fields = extract_identity_fields(f"Aadhaar\n{line}")["fields"]
                self.assertEqual(fields["id_number"], "")
