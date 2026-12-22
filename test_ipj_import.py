"""Tests for IPJ standards import helpers."""

import os
import tempfile
import unittest

import numpy as np

from xrf_ipj import (
    apply_compositions_to_roots,
    group_spectra_by_root,
    load_composition_csv,
    normalize_standard_name,
    read_ipj_project,
    spectrum_root_name,
)


TEST_IPJ = os.path.join(os.path.dirname(__file__), "data", "dylan_corsetti_slide_1_STROM.ipj")


class TestIpjImport(unittest.TestCase):
    def test_name_normalization(self):
        self.assertEqual(normalize_standard_name("Till 1"), normalize_standard_name("Till-1"))
        self.assertEqual(normalize_standard_name("Till_1"), normalize_standard_name("till1"))
        self.assertEqual(spectrum_root_name("Till-1_1"), "Till-1")
        self.assertEqual(spectrum_root_name("NIST_2586_3"), "NIST_2586")
        self.assertEqual(spectrum_root_name("Till-1"), "Till-1")

    def test_read_test_ipj(self):
        project = read_ipj_project(TEST_IPJ)
        self.assertEqual(project["project_name"], "dylan_corsetti_1")
        self.assertEqual(project["instrument"], "XGT7200")
        self.assertEqual(project["n_spectra"], 35)

        names = [spectrum["name"] for spectrum in project["spectra"]]
        self.assertIn("Spectrum 1", names)
        self.assertIn("Sum Spectrum", names)

        spectrum_1 = next(spectrum for spectrum in project["spectra"] if spectrum["name"] == "Spectrum 1")
        self.assertEqual(spectrum_1["n_channels"], 4096)
        self.assertAlmostEqual(spectrum_1["x"][0], -0.400, places=3)
        self.assertAlmostEqual(spectrum_1["x"][1] - spectrum_1["x"][0], 0.010, places=3)
        peak_energy = spectrum_1["x"][int(np.argmax(spectrum_1["y"]))]
        self.assertAlmostEqual(peak_energy, 1.75, places=2)

        groups = group_spectra_by_root(project["spectra"])
        self.assertNotIn("Sum Spectrum", groups)
        self.assertEqual(len(groups), 34)

    def test_composition_csv_layouts_and_matching(self):
        csv_a = "Element,Till 1,LKSD 1\nPb,22,82\nAs,18,40\n"
        csv_b = "Standard,Pb,As\nTill-1,22,18\nLKSD 1,82,40\n"

        for csv_text in (csv_a, csv_b):
            handle, path = tempfile.mkstemp(suffix=".csv")
            os.write(handle, csv_text.encode("utf-8"))
            os.close(handle)
            try:
                compositions = load_composition_csv(path)
                matched, unmatched_roots, unmatched_csv = apply_compositions_to_roots(
                    ["Till-1", "LKSD-1", "PACS-2"], compositions
                )
                self.assertEqual(matched["Till-1"]["Pb"], 22.0)
                self.assertEqual(matched["LKSD-1"]["As"], 40.0)
                self.assertEqual(unmatched_roots, ["PACS-2"])
                self.assertEqual(unmatched_csv, [])
            finally:
                os.remove(path)


if __name__ == "__main__":
    unittest.main()
