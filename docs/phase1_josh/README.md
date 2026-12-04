# Phase 1 — Josh's integration

**Status:** The scene and keyboard control work in headless SOFA tests. Team review are still pending. Changes are committed.

## Run

SOFA v26.06.00 on Linux, with SofaPython3 and SoftRobots:

```bash
/home/josh/Downloads/SOFA_v26.06.00_Linux/bin/runSofa -l SofaPython3 -l SoftRobots src/sofa/main.py
```

Press **Animate**; tap **Ctrl+Shift+W/S/R** for +0.35 mm / −0.35 mm / reset. `u` is the requested tendon displacement, not necessarily the actual shortening.

## Current model and evidence

- 100 mm tube; first 40 mm fixed; `dt = 0.01 s`; zero gravity. The integrated scene uses Anna's FEM builder, Annalisa's meshes, and Annapia's controller.
- Local integration fixes: explicit tetrahedral topology, corrected cable order and direct FEM mapping, plus a 3 mm/s command ramp in `main.py`. The cable uses the **10 N force cap from the shared config**; Project 1 does not explicitly require that limit.
- Headless checks: 6,069 tetrahedra, 812 fixed ROI nodes; a 0.35 mm command settled near tip `Y = 7.94 mm`. At requested `u = 3.85 mm`, the cap limited actual shortening to about 1.54 mm; the command ramp allowed reset to return smoothly toward straight. This high-command response still needs team review.

## Still to document for the meeting


- [ ] Group decision on whether a force cap is needed, the 3 mm/s test rate, and a usable `u` range. Update the top-level README only after these checks pass.
