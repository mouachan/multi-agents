"""Reaction barriers with AIMNet2-rxn and ASE (CPU), for a closed catalogue of reactions.

Two methods:
  - scan: relaxed scan of one angle (every other coordinate optimised at each point); the barrier
    is the highest point of the profile above the optimised reactant. Each constrained optimisation
    must converge: the result lists the points that did not.
  - neb: nudged elastic band between the optimised reactant and product, from an interpolated path,
    stopped after max_steps. A band that has not converged gives no barrier: the result says so.
Energies in kcal/mol, without zero-point energy.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable

import numpy as np
from ase import Atoms
from ase.constraints import FixInternals
from ase.mep import NEB
from ase.optimize import BFGS, FIRE

EV_TO_KCAL = 23.060548


@dataclass(frozen=True)
class Reaction:
    reactant: Callable[[], Atoms]
    product: Callable[[], Atoms]
    scan_angle: tuple[int, int, int]           # atoms of the scanned angle (the last one moves)
    scan_from: float                           # degrees, reactant side
    scan_to: float                             # degrees, product side
    published: dict = field(default_factory=dict)


def _hcn() -> Atoms:
    # H, C, N on a line: H-C 1.066 Å, C-N 1.153 Å
    return Atoms("HCN", positions=[[-1.066, 0, 0], [0, 0, 0], [1.153, 0, 0]])


def _hnc() -> Atoms:
    # same atom order (H, C, N): H bonded to N, C-N 1.169 Å, N-H 0.996 Å
    return Atoms("HCN", positions=[[1.169 + 0.996, 0, 0], [0, 0, 0], [1.169, 0, 0]])


REACTIONS: dict[str, Reaction] = {
    "HCN->HNC": Reaction(
        reactant=_hcn, product=_hnc,
        scan_angle=(2, 1, 0),                  # N-C-H: 180° in HCN, 0° in HNC; H moves
        scan_from=180.0, scan_to=0.0,
        published={
            "barrier_kcal_mol": [44.5, 48.2],
            "source": "https://pubs.rsc.org/en/content/getauthorversionpdf/d0cp06228f",
            "note": "range of published barriers; check the convention (with or without zero-point energy)",
        },
    ),
}


def _energy(atoms: Atoms) -> float:
    return float(atoms.get_potential_energy()) * EV_TO_KCAL


def _optimise(atoms: Atoms, fmax: float, steps: int) -> bool:
    opt = BFGS(atoms, logfile=None)
    return bool(opt.run(fmax=fmax, steps=steps))


def scan(reaction: Reaction, calc_factory, points: int = 37, fmax: float = 0.01, opt_steps: int = 200) -> dict:
    a, b, c = reaction.scan_angle
    reactant = reaction.reactant()
    reactant.calc = calc_factory()
    reactant_ok = _optimise(reactant, fmax, opt_steps)
    e0 = _energy(reactant)
    product = reaction.product()
    product.calc = calc_factory()
    product_ok = _optimise(product, fmax, opt_steps)
    e_product = _energy(product)

    profile, not_converged = [], []
    atoms = reaction.reactant()
    # The moving atom c is placed at each angle in a fixed plane through a and b, at its current
    # distance from b (Atoms.set_angle cannot rotate out of a linear molecule). Strictly linear
    # angles are singular for the angle constraint: the scan stops 1° inside.
    u = atoms.positions[a] - atoms.positions[b]
    u /= np.linalg.norm(u)
    w = np.cross(u, [0.0, 0.0, 1.0])
    if np.linalg.norm(w) < 1e-6:
        w = np.cross(u, [0.0, 1.0, 0.0])
    w /= np.linalg.norm(w)
    angles = np.clip(np.linspace(reaction.scan_from, reaction.scan_to, points), 1.0, 179.0)
    for angle in angles:
        atoms = atoms.copy()
        atoms.set_constraint()
        ub = atoms.positions[a] - atoms.positions[b]
        ub /= np.linalg.norm(ub)
        wb = w - np.dot(w, ub) * ub
        wb /= np.linalg.norm(wb)
        r = np.linalg.norm(atoms.positions[c] - atoms.positions[b])
        theta = np.radians(float(angle))
        atoms.positions[c] = atoms.positions[b] + r * (np.cos(theta) * ub + np.sin(theta) * wb)
        atoms.set_constraint(FixInternals(angles_deg=[[float(angle), [a, b, c]]]))
        atoms.calc = calc_factory()
        ok = _optimise(atoms, fmax, opt_steps)
        e = _energy(atoms) - e0
        profile.append({"angle_deg": round(float(angle), 1), "energy_kcal_mol": round(e, 2), "converged": ok})
        if not ok:
            not_converged.append(round(float(angle), 1))
    top = max(profile, key=lambda p: p["energy_kcal_mol"])
    return {
        "barrier_kcal_mol": round(top["energy_kcal_mol"], 2),
        "reaction_energy_kcal_mol": round(e_product - e0, 2),
        "transition_angle_deg": top["angle_deg"],
        "converged": reactant_ok and product_ok and not not_converged,
        "points": len(profile),
        "points_not_converged": not_converged,
        "profile": profile,
    }


def neb(reaction: Reaction, calc_factory, images: int = 7, max_steps: int = 100, fmax: float = 0.05,
        fmax_ends: float = 0.01, opt_steps: int = 200) -> dict:
    reactant = reaction.reactant()
    reactant.calc = calc_factory()
    _optimise(reactant, fmax_ends, opt_steps)
    product = reaction.product()
    product.calc = calc_factory()
    _optimise(product, fmax_ends, opt_steps)
    e0 = _energy(reactant)

    band = [reactant] + [reactant.copy() for _ in range(images)] + [product]
    for image in band[1:-1]:
        image.calc = calc_factory()
    path = NEB(band, climb=True, method="improvedtangent")
    path.interpolate()                          # straight line in Cartesian coordinates
    opt = FIRE(path, logfile=None)
    converged = bool(opt.run(fmax=fmax, steps=max_steps))
    energies = [_energy(image) - e0 for image in band]
    return {
        "barrier_kcal_mol": round(max(energies), 2),
        "reaction_energy_kcal_mol": round(energies[-1], 2),
        "converged": converged,
        "steps": int(opt.nsteps),
        "images": images,
        "profile_kcal_mol": [round(e, 2) for e in energies],
    }


def compute(reaction_name: str, method: str, calc_factory, model_version: str, max_steps: int = 100) -> dict:
    reaction = REACTIONS.get(reaction_name)
    if reaction is None:
        return {"error": f"unknown reaction {reaction_name!r}", "catalogue": sorted(REACTIONS)}
    if method not in ("neb", "scan"):
        return {"error": f"unknown method {method!r}", "methods": ["neb", "scan"]}
    t0 = time.time()
    result = scan(reaction, calc_factory) if method == "scan" else neb(reaction, calc_factory, max_steps=max_steps)
    result.update({
        "reaction": reaction_name,
        "method": method,
        "unit": "kcal/mol",
        "zero_point_energy": False,
        "duration_s": round(time.time() - t0, 2),
        "model": model_version,
        "published": reaction.published,
    })
    if not result["converged"]:
        result["warning"] = (
            "NOT CONVERGED: this barrier is not a result and must not be reported as one; "
            "use another method" if method == "neb" else
            "NOT CONVERGED: some constrained optimisations did not converge; the barrier is not reliable")
    return result
