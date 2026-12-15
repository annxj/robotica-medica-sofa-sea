"""Sezione 8.1: legge materiale Nitinol con isteresi (carico/scarico).

Responsabilità del modulo:
1. Rilevare la fase meccanica (loading / unloading / hold) dalla velocità
   dello spostamento del tendine u1 (a valle della molla SEA).
2. Calcolare il modulo di Young equivalente E(t) tra E_load (77000 MPa) ed
   E_unload (65000 MPa), con banda morta e transizione morbida opzionale.
3. Fornire la componente di isteresi materiale F_hyst_mat (0.40 N) per il
   bilancio di forze del SEA in TendonController (sezione 8.2).
4. Aggiornare in sicurezza tube.FEM.youngModulus nella scena SOFA costruita
   da Anna (src/sofa/scene_builder.py).

Unità coerenti con config/project_config.json: mm, N, s, MPa.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, Mapping
import math


Phase = Literal["loading", "unloading", "hold"]
Branch = Literal["loading", "unloading"]


@dataclass(frozen=True)
class NitinolMaterialConfig:
    young_load_mpa: float = 77000.0
    young_unload_mpa: float = 65000.0
    material_hysteresis_n: float = 0.40
    phase_vel_deadband_mm_s: float = 0.05
    young_transition_tau_s: float = 0.05
    hysteresis_vel_scale_mm_s: float = 0.20
    fem_update_tolerance_mpa: float = 1.0

    @classmethod
    def from_project_config(cls, config: Mapping[str, Any]) -> "NitinolMaterialConfig":
        material = config.get("material", {})
        sea = config.get("sea", {})
        if not isinstance(material, Mapping) or not isinstance(sea, Mapping):
            raise TypeError("config['material'] e config['sea'] devono essere dizionari.")

        cfg = cls(
            young_load_mpa=float(material.get("young_load_mpa", 77000.0)),
            young_unload_mpa=float(material.get("young_unload_mpa", 65000.0)),
            material_hysteresis_n=float(sea.get("material_hysteresis_n", 0.40)),
            phase_vel_deadband_mm_s=float(material.get("phase_vel_deadband_mm_s", 0.05)),
            young_transition_tau_s=float(material.get("young_transition_tau_s", 0.05)),
            hysteresis_vel_scale_mm_s=float(material.get("hysteresis_vel_scale_mm_s", 0.20)),
            fem_update_tolerance_mpa=float(material.get("fem_update_tolerance_mpa", 1.0)),
        )
        cfg.validate()
        return cfg

    def validate(self) -> None:
        if self.young_load_mpa <= 0.0 or self.young_unload_mpa <= 0.0:
            raise ValueError("I moduli di Young devono essere positivi.")
        if self.young_unload_mpa > self.young_load_mpa:
            raise ValueError(
                f"Atteso E_unload <= E_load, ricevuto "
                f"E_unload={self.young_unload_mpa}, E_load={self.young_load_mpa}."
            )
        if self.material_hysteresis_n < 0.0:
            raise ValueError("material_hysteresis_n deve essere >= 0.")
        if self.phase_vel_deadband_mm_s < 0.0:
            raise ValueError("phase_vel_deadband_mm_s deve essere >= 0.")
        if self.young_transition_tau_s < 0.0:
            raise ValueError("young_transition_tau_s deve essere >= 0.")
        if self.hysteresis_vel_scale_mm_s <= 0.0:
            raise ValueError("hysteresis_vel_scale_mm_s deve essere > 0.")
        if self.fem_update_tolerance_mpa < 0.0:
            raise ValueError("fem_update_tolerance_mpa deve essere >= 0.")


@dataclass(frozen=True)
class NitinolState:
    """Stato istantaneo della legge materiale, utile anche per il logging CSV."""

    u1_mm: float
    u1_dot_mm_s: float
    phase: Phase
    active_branch: Branch
    young_target_mpa: float
    young_current_mpa: float
    hysteresis_force_n: float
    fem_updated: bool = False


class NitinolMaterialLaw:
    """Legge materiale Nitinol indipendente da SOFA (testabile offline)."""

    def __init__(self, cfg: NitinolMaterialConfig) -> None:
        cfg.validate()
        self.cfg = cfg
        self._prev_u1_mm: float | None = None
        self._active_branch: Branch = "loading"
        self._young_current_mpa: float = cfg.young_load_mpa
        self._last_state: NitinolState = NitinolState(
            u1_mm=0.0,
            u1_dot_mm_s=0.0,
            phase="hold",
            active_branch="loading",
            young_target_mpa=cfg.young_load_mpa,
            young_current_mpa=cfg.young_load_mpa,
            hysteresis_force_n=0.0,
            fem_updated=False,
        )

    @classmethod
    def from_project_config(cls, config: Mapping[str, Any]) -> "NitinolMaterialLaw":
        return cls(NitinolMaterialConfig.from_project_config(config))

    @property
    def state(self) -> NitinolState:
        return self._last_state

    def reset(self, u1_mm: float = 0.0, initial_branch: Branch = "loading") -> NitinolState:
        self._prev_u1_mm = float(u1_mm)
        self._active_branch = initial_branch
        e0 = (
            self.cfg.young_load_mpa
            if initial_branch == "loading"
            else self.cfg.young_unload_mpa
        )
        self._young_current_mpa = e0
        self._last_state = NitinolState(
            u1_mm=float(u1_mm),
            u1_dot_mm_s=0.0,
            phase="hold",
            active_branch=initial_branch,
            young_target_mpa=e0,
            young_current_mpa=e0,
            hysteresis_force_n=0.0,
            fem_updated=False,
        )
        return self._last_state

    def hysteresis_force(self, u1_dot_mm_s: float) -> float:
        """Forza di isteresi materiale F_hyst_mat [N] regolarizzata con tanh."""
        if self.cfg.material_hysteresis_n == 0.0:
            return 0.0
        return self.cfg.material_hysteresis_n * math.tanh(
            u1_dot_mm_s / self.cfg.hysteresis_vel_scale_mm_s
        )

    def step(self, u1_mm: float, dt_s: float, u1_dot_mm_s: float | None = None) -> NitinolState:
        """Avanza la legge materiale di un passo temporale dt_s."""
        if dt_s <= 0.0 or not math.isfinite(dt_s):
            raise ValueError(f"dt_s deve essere positivo e finito, ricevuto {dt_s!r}.")

        u1 = float(u1_mm)
        if u1_dot_mm_s is None:
            if self._prev_u1_mm is None:
                v = 0.0
            else:
                v = (u1 - self._prev_u1_mm) / dt_s
        else:
            v = float(u1_dot_mm_s)
        self._prev_u1_mm = u1

        deadband = self.cfg.phase_vel_deadband_mm_s
        if v > deadband:
            phase: Phase = "loading"
            self._active_branch = "loading"
        elif v < -deadband:
            phase = "unloading"
            self._active_branch = "unloading"
        else:
            phase = "hold"

        e_target = (
            self.cfg.young_load_mpa
            if self._active_branch == "loading"
            else self.cfg.young_unload_mpa
        )

        tau = self.cfg.young_transition_tau_s
        if tau <= 0.0:
            self._young_current_mpa = e_target
        else:
            alpha = 1.0 - math.exp(-dt_s / tau)
            self._young_current_mpa += alpha * (e_target - self._young_current_mpa)

        f_hyst = self.hysteresis_force(v)

        self._last_state = NitinolState(
            u1_mm=u1,
            u1_dot_mm_s=v,
            phase=phase,
            active_branch=self._active_branch,
            young_target_mpa=e_target,
            young_current_mpa=self._young_current_mpa,
            hysteresis_force_n=f_hyst,
            fem_updated=False,
        )
        return self._last_state


# ---------------------------------------------------------------------------
# Integrazione con TetrahedronFEMForceField di SOFA (tube.FEM)
# ---------------------------------------------------------------------------

def _resolve_fem_component(tube_or_fem: Any) -> Any:
    """Accetta sia il nodo Tube di Anna (con oggetto FEM) sia il FEM diretto."""
    fem = getattr(tube_or_fem, "FEM", None)
    if fem is not None:
        return fem
    if hasattr(tube_or_fem, "findData") and tube_or_fem.findData("youngModulus") is not None:
        return tube_or_fem
    if hasattr(tube_or_fem, "youngModulus"):
        return tube_or_fem
    raise AttributeError(
        "Impossibile trovare TetrahedronFEMForceField: passare il nodo `tube` "
        "(con oggetto 'FEM') oppure direttamente `tube.FEM`."
    )


def _get_young_modulus_data(fem: Any) -> Any:
    if hasattr(fem, "findData"):
        data = fem.findData("youngModulus")
        if data is not None:
            return data
    if hasattr(fem, "youngModulus"):
        return getattr(fem, "youngModulus")
    raise AttributeError("Il componente FEM non espone il dato 'youngModulus'.")


def read_fem_young_modulus(tube_or_fem: Any) -> float:
    """Legge il modulo di Young corrente [MPa] da tube.FEM in SofaPython3."""
    fem = _resolve_fem_component(tube_or_fem)
    data = _get_young_modulus_data(fem)
    val = getattr(data, "value", data)
    if hasattr(val, "__len__"):
        return float(val[0])
    return float(val)


def apply_young_modulus_to_fem(
    tube_or_fem: Any,
    young_mpa: float,
    call_reinit: bool = True,
) -> None:
    """Aggiorna youngModulus [MPa] su TetrahedronFEMForceField in modo portabile."""
    if young_mpa <= 0.0 or not math.isfinite(young_mpa):
        raise ValueError(f"young_mpa non valido: {young_mpa!r}")

    fem = _resolve_fem_component(tube_or_fem)
    data = _get_young_modulus_data(fem)
    current = getattr(data, "value", data)
    e_val = float(young_mpa)

    if hasattr(current, "__len__"):
        n = max(len(current), 1)
        new_value: Any = [e_val] * n
    else:
        new_value = e_val

    if hasattr(data, "value"):
        data.value = new_value
    else:
        setattr(fem, "youngModulus", new_value)

    if call_reinit and hasattr(fem, "reinit"):
        fem.reinit()


class NitinolFEMUpdater:
    """Interfaccia ad alto livello da usare nel controller di Annapia (8.2) e nei test."""

    def __init__(
        self,
        tube_or_fem: Any,
        config: Mapping[str, Any],
        call_reinit: bool = True,
    ) -> None:
        self.fem = _resolve_fem_component(tube_or_fem)
        self.law = NitinolMaterialLaw.from_project_config(config)
        self.call_reinit = call_reinit
        self._last_applied_mpa: float | None = None

    @property
    def state(self) -> NitinolState:
        return self.law.state

    def initialize(self, u1_mm: float = 0.0) -> NitinolState:
        """Allinea tube.FEM allo stato iniziale (E_load) subito dopo init()."""
        state = self.law.reset(u1_mm=u1_mm, initial_branch="loading")
        apply_young_modulus_to_fem(
            self.fem, state.young_current_mpa, call_reinit=self.call_reinit
        )
        self._last_applied_mpa = state.young_current_mpa
        return NitinolState(**{**state.__dict__, "fem_updated": True})

    def update(
        self,
        u1_mm: float,
        dt_s: float,
        u1_dot_mm_s: float | None = None,
    ) -> NitinolState:
        """Aggiorna stato Nitinol e scrive su tube.FEM solo se |ΔE| >= tolleranza."""
        state = self.law.step(u1_mm=u1_mm, dt_s=dt_s, u1_dot_mm_s=u1_dot_mm_s)
        tol = self.law.cfg.fem_update_tolerance_mpa

        fem_updated = False
        if (
            self._last_applied_mpa is None
            or abs(state.young_current_mpa - self._last_applied_mpa) >= tol
        ):
            apply_young_modulus_to_fem(
                self.fem, state.young_current_mpa, call_reinit=self.call_reinit
            )
            self._last_applied_mpa = state.young_current_mpa
            fem_updated = True

        return NitinolState(**{**state.__dict__, "fem_updated": fem_updated})