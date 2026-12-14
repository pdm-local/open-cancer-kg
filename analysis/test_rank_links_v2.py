"""Synthetic development checks for conservative link flags."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from rank_links_v2 import adjusted_score, context_flags  # noqa: E402

class SyntheticCounterexamples(unittest.TestCase):
    def test_nano_delivery_and_new_partner_are_flagged(self):
        paper = {"text": "T-DM1-loaded nanoparticles were studied in breast cancer cells.",
                 "document_type": "research_paper", "study_phase": "preclinical"}
        trial = {"title": "T-DM1 plus pembrolizumab for breast cancer",
                 "text": "Registered combination of T-DM1 and pembrolizumab for breast cancer.",
                 "registered_interventions": ["T-DM1 (DRUG)", "Pembrolizumab (DRUG)"]}
        flags = context_flags(paper, trial, {"compound": ["t dm1"]})
        self.assertIn("formulation_not_confirmed_in_trial", flags)
        self.assertIn("partner_not_named_in_cached_paper", flags)
        self.assertLess(adjusted_score(70, flags), 70)

    def test_opposite_alk_eligibility_is_flagged(self):
        paper = {"text": "An ALK+ NSCLC patient received ceritinib.",
                 "document_type": "research_paper", "study_phase": "unknown"}
        trial = {"title": "Ceritinib in ALK-negative NSCLC", "text": "",
                 "registered_interventions": ["Ceritinib (DRUG)"]}
        flags = context_flags(paper, trial, {"compound": ["ceritinib"]})
        self.assertIn("biomarker_polarity_conflict", flags)

    def test_review_does_not_gain_treatment_priority(self):
        paper = {"text": "A review of abiraterone and microbiota in prostate cancer.",
                 "document_type": "review", "study_phase": "unknown"}
        trial = {"title": "Abiraterone pharmacogenetics", "text": "",
                 "registered_interventions": ["Abiraterone (DRUG)"]}
        self.assertIn("paper_review", context_flags(paper, trial, {"compound": ["abiraterone"]}))

    def test_resistance_paper_and_first_line_trial_are_flagged(self):
        paper = {"title": "ALK inhibitor resistance mechanisms in an NSCLC case",
                 "text": "A patient progressed after ceritinib and received lorlatinib.",
                 "document_type": "research_paper", "study_phase": "preclinical"}
        trial = {"title": "First-line lorlatinib versus crizotinib in NSCLC",
                 "text": "", "registered_interventions": ["Lorlatinib (DRUG)", "Crizotinib (DRUG)"]}
        flags = context_flags(paper, trial, {"compound": ["lorlatinib"]})
        self.assertIn("line_of_therapy_context_gap", flags)
        self.assertEqual(adjusted_score(70, ["paper_preclinical"]), 70)

    def test_different_title_drug_and_trial_partner_are_flagged(self):
        paper = {"title": "Lurbinectedin with ATR inhibition in small cell lung cancer",
                 "text": "Lurbinectedin was combined with berzosertib in cell lines.",
                 "compounds": ["lurbinectedin", "berzosertib"],
                 "document_type": "research_paper", "study_phase": "preclinical"}
        trial = {"title": "Berzosertib plus sacituzumab govitecan",
                 "text": "", "registered_interventions": [
                     "Berzosertib (DRUG)", "Sacituzumab Govitecan (DRUG)"]}
        flags = context_flags(paper, trial, {"compound": ["berzosertib"]})
        self.assertIn("paper_title_compound_not_registered_in_trial", flags)
        self.assertIn("partner_not_named_in_cached_paper", flags)

    def test_structured_compound_field_does_not_crash(self):
        paper = {"title": "Lurbinectedin in cells", "text": "Lurbinectedin was studied.",
                 "compounds": [{"name": "Lurbinectedin", "type": "inhibitor"}],
                 "document_type": "research_paper", "study_phase": "unknown"}
        trial = {"title": "Another drug", "text": "",
                 "registered_interventions": ["Other drug (DRUG)"]}
        flags = context_flags(paper, trial, {"compound": ["other drug"]})
        self.assertIn("paper_title_compound_not_registered_in_trial", flags)

    def test_nanoparticle_name_is_not_a_second_drug(self):
        paper = {"title": "NPs-T-DM1 delivery in breast cancer",
                 "text": "NPs-T-DM1 nanoparticle delivery was studied.",
                 "compounds": ["T-DM1", "NPs-T-DM1"],
                 "document_type": "research_paper", "study_phase": "preclinical"}
        trial = {"title": "T-DM1 treatment", "text": "",
                 "registered_interventions": ["T-DM1 (DRUG)"]}
        flags = context_flags(paper, trial, {"compound": ["t dm1"]})
        self.assertNotIn("paper_title_compound_not_registered_in_trial", flags)

if __name__ == "__main__":
    unittest.main()
