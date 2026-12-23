# Scientific Calculations MCP Server

**MCP Server Summary:**
Computes the energy barrier of a chemical reaction with **AIMNet2-rxn**, a machine-learned
interatomic potential served by OpenShift AI (KServe InferenceService, custom runtime, CPU). The
whole calculation runs next to the model, which an optimisation calls hundreds of times: the tool
sends the reaction and the method, the model server returns the result.

## Features
- `compute_reaction_barrier(reaction, method)`: barrier and reaction energy in kcal/mol (without
  zero-point energy), whether the calculation converged, its steps and duration, the model version
- Two methods: **scan** (relaxed scan of the reacting angle, every point optimised) and **neb**
  (nudged elastic band from an interpolated path, at most 100 steps)
- A calculation that did not converge returns `"converged": false` with a warning, never a barrier to
  report: the agent runs the other method
- The published reference values and their source in every result (HCN → HNC: 44.5–48.2 kcal/mol)
- Closed catalogue of reactions and methods: no free input from the model reaches the model server
- Read-only, no database

## Model
AIMNet2-rxn (`aimnet2-rxn_0`): code and weights under the MIT license (elements H, C, N, O). The
weights are downloaded by the KServe storage initializer when the model is deployed, never stored in
the image.

## Used by
Science Agent (Recherche profile).
