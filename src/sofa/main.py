"""SOFA scene entry point for Phase 1 integration (Josh).

Anna's ``build_robot`` returns (tube, cable, tip). Annapia's Phase 1 controller
currently lives in ``control/tendon_controller.py`` and accepts cable, tip, and
step_mm. The full scene still needs Anna's SOFA validation.
"""

from importlib.util import module_from_spec, spec_from_file_location
import json
import math
from pathlib import Path
import sys

import Sofa


REPO_ROOT = Path(__file__).resolve().parents[2]


class Phase1CableCommandRamp(Sofa.Core.Controller):
    """Apply manual tendon targets gradually without SOFA's delayed feedback limiter."""

    def __init__(self, actuator, manual_controller, max_step_mm, max_force_n):
        super().__init__()
        self.name = "Phase1CableCommandRamp"
        self.actuator = actuator
        self.manual_controller = manual_controller
        self.max_step_mm = max_step_mm
        self.max_force_n = max_force_n
        self.applied_u = 0.0

    def onAnimateBeginEvent(self, event):
        actual_u = float(self.actuator.findData("displacement").value)
        force = float(self.actuator.findData("force").value)

        # If the force cap prevents more shortening, keep the command near the
        # achieved displacement. A later reset can then begin unloading at once.
        if force >= self.max_force_n - 0.01 and self.applied_u > actual_u:
            self.applied_u = actual_u

        target_u = float(self.manual_controller.u)
        delta = max(-self.max_step_mm, min(self.max_step_mm, target_u - self.applied_u))
        self.applied_u += delta
        self.actuator.findData("value").value = [self.applied_u]


def _load_module(name, filename):
    spec = spec_from_file_location(name, filename)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot import {filename}")
    module = module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def createScene(rootNode):
    rootNode.addObject(
        "RequiredPlugin",
        pluginName=[
            "SofaPython3",
            "SoftRobots",
            "Sofa.Component.AnimationLoop",
            "Sofa.Component.Constraint.Lagrangian.Correction",
            "Sofa.Component.Constraint.Lagrangian.Solver",
            "Sofa.Component.Constraint.Projective",
            "Sofa.Component.Engine.Select",
            "Sofa.Component.IO.Mesh",
            "Sofa.Component.LinearSolver.Direct",
            "Sofa.Component.Mapping.Linear",
            "Sofa.Component.Mass",
            "Sofa.Component.ODESolver.Backward",
            "Sofa.Component.SolidMechanics.FEM.Elastic",
            "Sofa.Component.StateContainer",
            "Sofa.Component.Topology.Container.Constant",
            "Sofa.Component.Topology.Container.Dynamic",
            "Sofa.Component.Visual",
            "Sofa.GL.Component.Rendering3D",
        ],
    )

    config_path = REPO_ROOT / "config" / "project_config.json"
    with config_path.open(encoding="utf-8") as stream:
        config = json.load(stream)

    rootNode.dt = float(config["simulation"]["dt_s"])
    rootNode.gravity = [0.0, 0.0, 0.0]  # Initial free-motion test.
    rootNode.addObject("FreeMotionAnimationLoop")
    rootNode.addObject(
        "BlockGaussSeidelConstraintSolver", tolerance=1e-5, maxIterations=100
    )

    builder = _load_module(
        "project_scene_builder", REPO_ROOT / "src" / "sofa" / "scene_builder.py"
    )
    controller_module = _load_module(
        "project_tendon_controller", REPO_ROOT / "src" / "control" / "tendon_controller.py"
    )
    tube, cable, tip = builder.build_robot(rootNode, REPO_ROOT, config)
    manual_controller = controller_module.TendonController(
        cable=cable,
        tip=tip,
        step_mm=float(config["sea"]["motor_step_mm"]),
    )
    rootNode.addObject(manual_controller)

    rate = float(config["sea"]["phase1_max_cable_rate_mm_s"])
    dt = float(config["simulation"]["dt_s"])
    if not math.isfinite(rate) or rate <= 0.0 or not math.isfinite(dt) or dt <= 0.0:
        raise ValueError("Phase 1 cable rate and simulation dt must be positive and finite")
    rootNode.addObject(
        Phase1CableCommandRamp(
            actuator=cable.aCableActuator,
            manual_controller=manual_controller,
            max_step_mm=rate * dt,
            max_force_n=float(config["sea"]["max_tendon_force_n"]),
        )
    )
    return rootNode
