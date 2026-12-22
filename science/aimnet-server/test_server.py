"""The calculation flow with ASE's EMT potential in place of AIMNet2 (fast, no weights): the numbers
mean nothing here, the fields and the refusals do. Run: pytest science/aimnet-server"""
from ase.calculators.emt import EMT

import barrier


def test_scan_gives_a_converged_profile_from_reactant_to_product():
    result = barrier.compute("HCN->HNC", "scan", EMT, "emt")
    assert result["method"] == "scan" and result["unit"] == "kcal/mol"
    assert result["points"] == 37 and len(result["profile"]) == 37
    assert result["profile"][0]["angle_deg"] == 179.0 and result["profile"][-1]["angle_deg"] == 1.0
    assert set(result) >= {"barrier_kcal_mol", "reaction_energy_kcal_mol", "converged", "duration_s", "published"}


def test_a_neb_stopped_before_convergence_says_it_is_not_a_result():
    result = barrier.compute("HCN->HNC", "neb", EMT, "emt", max_steps=2)
    assert result["converged"] is False and result["steps"] == 2
    assert result["warning"].startswith("NOT CONVERGED")


def test_unknown_reaction_or_method_is_refused_with_the_catalogue():
    assert barrier.compute("H2O->OH", "scan", EMT, "emt")["catalogue"] == ["HCN->HNC"]
    assert barrier.compute("HCN->HNC", "dft", EMT, "emt")["methods"] == ["neb", "scan"]
