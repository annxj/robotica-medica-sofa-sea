"""
TendonController - Fase 2 (SEA + Nitinol)
Progetto SOFA, unità mm-N-s-MPa.

Dipendenze:
- SofaPython3 / SOFA
- controllo.py di Annalisa, che espone NitinolFEMUpdater
- Oggetti restituiti da build_robot().

IMPORTANTE PER L'INTEGRAZIONE:
1. Il CableConstraint deve essere creato da scene_builder.py con valueType="force".
2. Passare u1_reader se la propria versione SOFA non espone il Data "displacement"
   sul componente aCableActuator. Il reader deve restituire lo spostamento lato
   tendine in mm, con il segno verificato e riferito allo zero iniziale.
3. Per contact_hold passare contact_reader, che restituisce (forza_normale_N,
   contatto_attivo). La forza deve provenire dal solver SOFA, non da una formula
   artificiale basata sullo spostamento.
4. Per aggiornare anche tube.FEM.youngModulus, passare nitinol_updater,
   creato con NitinolFEMUpdater(tube, config) dal modulo controllo.py.
"""

from __future__ import annotations

import math
from typing import Any, Callable, Mapping, Optional, Tuple

import Sofa
from Sofa.constants import Key


def _read_data(component: Any, name: str) -> Any:
    """Legge un Data SOFA e restituisce il suo valore Python."""
    if component is None:
        raise AttributeError(f"Componente SOFA assente mentre si legge {name!r}.")
    if hasattr(component, "findData"):
        data = component.findData(name)
        if data is not None:
            return getattr(data, "value", data)
    if hasattr(component, name):
        data = getattr(component, name)
        return getattr(data, "value", data)
    raise AttributeError(
        f"Il componente {component!r} non espone il Data SOFA {name!r}. "
        "Passare un reader esplicito al controller."
    )


def _scalar(value: Any) -> float:
    """Converte un Data SOFA scalare o a un elemento in float."""
    if hasattr(value, "tolist"):
        value = value.tolist()
    if isinstance(value, (list, tuple)):
        if not value:
            raise ValueError("Ricevuto un Data SOFA vuoto.")
        value = value[0]
    return float(value)


def _cfg(config: Mapping[str, Any], section: str, key: str, default: Any) -> Any:
    values = config.get(section, {})
    if not isinstance(values, Mapping):
        raise TypeError(f"config[{section!r}] deve essere un dizionario.")
    return values.get(key, default)


class TendonController(Sofa.Core.Controller):
    """
    Controller Fase 2.

    Tasti:
      W / freccia SU  : aumenta il comando motore in manual
      S / freccia GIU : diminuisce il comando motore in manual
      R               : reset del comando (non altera lo zero fisico u1)
      1               : modalità manual
      2               : modalità free_cycle
      3               : modalità contact_hold

    È anche possibile cambiare modalità dall'esterno con set_mode().
    """

    def __init__(
        self,
        cable: Any,
        tip: Any,
        step_mm: float = 0.35,
        config: Optional[Mapping[str, Any]] = None,
        root: Any = None,
        tube: Any = None,
        nitinol_updater: Any = None,
        u1_reader: Optional[Callable[[], float]] = None,
        contact_reader: Optional[Callable[[], Tuple[float, bool]]] = None,
        logger: Any = None,
    ):
        super().__init__()

        self.config = config or {}
        self.root = root
        self.tip = tip
        self.logger = logger
        self.nitinol_updater = nitinol_updater

        # CableConstraint creato da Anna.
        self.actuator = getattr(cable, "aCableActuator", cable)

        self.step_mm = float(step_mm)
        self.k_spring = float(_cfg(self.config, "sea", "k_spring", 1.2))
        self.damping_c = float(_cfg(self.config, "sea", "damping_c", 1.5))
        self.fh_spring = float(_cfg(self.config, "sea", "spring_hysteresis_n", 0.45))
        self.t_max = float(_cfg(self.config, "sea", "t_max_n", 10.0))
        self.u_max = float(_cfg(self.config, "sea", "u_max_mm", 6.0))
        self.cycle_speed = float(_cfg(self.config, "sea", "cycle_speed_mm_s", 1.2))
        self.motor_rate = float(_cfg(self.config, "sea", "motor_rate_mm_s", 1.2))
        self.dt_fallback = float(_cfg(self.config, "simulation", "dt_s", 0.01))

        self.contact_target_n = float(_cfg(self.config, "sea", "contact_target_n", 0.020))
        self.contact_tolerance_n = float(_cfg(self.config, "sea", "contact_tolerance_n", 0.002))
        self.contact_settle_s = float(_cfg(self.config, "sea", "contact_settle_s", 0.5))
        self.contact_eval_s = float(_cfg(self.config, "sea", "contact_eval_s", 5.0))
        self.contact_kp = float(_cfg(self.config, "sea", "contact_kp_mm_per_n", 10.0))
        self.contact_ki = float(_cfg(self.config, "sea", "contact_ki_mm_per_ns", 2.0))
        self.contact_sign = float(_cfg(self.config, "sea", "contact_control_sign", 1.0))
        self.contact_max_speed = float(_cfg(self.config, "sea", "contact_max_speed_mm_s", 1.2))

        self.u1_sign = float(_cfg(self.config, "sea", "u1_sign", 1.0))
        self.material_hyst_n = float(_cfg(self.config, "sea", "material_hysteresis_n", 0.40))
        self.material_hyst_scale = float(
            _cfg(self.config, "material", "hysteresis_vel_scale_mm_s", 0.20)
        )

        if self.step_mm <= 0 or self.k_spring < 0 or self.damping_c < 0:
            raise ValueError("step_mm deve essere >0; k_spring e damping_c devono essere >=0.")
        if self.t_max <= 0 or self.u_max <= 0 or self.cycle_speed <= 0 or self.motor_rate <= 0:
            raise ValueError("t_max_n, u_max_mm, cycle_speed_mm_s e motor_rate_mm_s devono essere >0.")
        if self.dt_fallback <= 0:
            raise ValueError("simulation.dt_s deve essere >0.")

        self._u1_reader = u1_reader or self._read_u1_from_sofa
        self._contact_reader = contact_reader

        self.u = 0.0                         # u2 applicato: comando motore [mm]
        self.u_target = 0.0                  # setpoint manuale, raggiunto con rampa limitata
        self.u1 = 0.0                        # lato tendine [mm], relativo allo zero iniziale
        self._u1_zero_raw: Optional[float] = None
        self.delta_ls = 0.0
        self.delta_ls_prev = 0.0
        self.v_spring = 0.0
        self.t_tendon = 0.0
        self.direction = 1                   # +1 carico, -1 scarico
        self._hysteresis_initialized = False  # evita precarico isteretico all'avvio
        self.mode = "manual"
        self._pending_status = False
        self._tip_y0: Optional[float] = None
        self.time_s = 0.0

        # Stato del ciclo triangolare.
        self._cycle_direction = 1

        # Stato PI e finestra di valutazione contact_hold.
        self._contact_integral = 0.0
        self._contact_settle_elapsed = 0.0
        self._contact_eval_elapsed = 0.0
        self._contact_eval_forces = []
        self.contact_eval_started = False

        # Verifica / imposta valueType=force, se il Data è disponibile.
        try:
            _read_data(self.actuator, "valueType")
            self.actuator.findData("valueType").value = "force"
        except (AttributeError, TypeError):
            # La scena deve comunque essere costruita in force mode.
            print("[TendonController] ATTENZIONE: verificare valueType='force' in scene_builder.py.")

        # Inizializza il materiale e allinea il FEM al ramo di carico.
        if self.nitinol_updater is not None:
            try:
                self.nitinol_updater.initialize(u1_mm=0.0)
            except Exception as exc:
                raise RuntimeError(f"Inizializzazione NitinolFEMUpdater fallita: {exc}") from exc

        # Legge il riferimento iniziale del tendine.
        try:
            raw_u1 = float(self._u1_reader())
            self._u1_zero_raw = raw_u1
        except Exception as exc:
            raise RuntimeError(
                "Impossibile leggere lo spostamento lato tendine u1. "
                "Passare u1_reader=lambda: ... con il Data displacement corretto "
                "per la versione SOFA installata."
            ) from exc

        self._write_actuator_value(0.0)
        print("[TendonController] Fase 2 inizializzata in modalità manual.")
        print("[TendonController] Tasti: W/S, R, 1=manual, 2=free_cycle, 3=contact_hold.")

    # ------------------------------------------------------------------
    # Letture / scritture SOFA
    # ------------------------------------------------------------------

    def _read_u1_from_sofa(self) -> float:
        """Tentativo standard: legge displacement dal CableConstraint."""
        try:
            value = _read_data(self.actuator, "displacement")
        except AttributeError:
            value = _read_data(getattr(self.actuator, "getContext", lambda: None)(), "displacement")
        return _scalar(value) * self.u1_sign

    def _write_actuator_value(self, tension_n: float) -> None:
        """Scrive la tensione richiesta sul CableConstraint in force mode."""
        self.actuator.findData("value").value = [float(tension_n)]

    def _get_dt(self, event: Any = None) -> float:
        """Usa il dt della scena SOFA; fallback esplicito solo se non leggibile."""
        if self.root is not None:
            try:
                dt = _scalar(_read_data(self.root, "dt"))
                if dt > 0 and math.isfinite(dt):
                    return dt
            except Exception:
                pass
        if isinstance(event, Mapping):
            for key in ("dt", "dt_s"):
                if key in event:
                    dt = float(event[key])
                    if dt > 0 and math.isfinite(dt):
                        return dt
        return self.dt_fallback

    def _read_tip(self) -> Tuple[float, float, float]:
        pos = self.tip.get_position()
        return float(pos[0]), float(pos[1]), float(pos[2])

    def _read_contact(self) -> Tuple[float, bool]:
        if self._contact_reader is None:
            return 0.0, False
        force_n, active = self._contact_reader()
        force_n = max(0.0, float(force_n))
        return force_n, bool(active)

    # ------------------------------------------------------------------
    # Modalità
    # ------------------------------------------------------------------

    def set_mode(self, mode: str) -> None:
        mode = str(mode).lower()
        if mode not in ("manual", "free_cycle", "contact_hold"):
            raise ValueError("mode deve essere manual, free_cycle oppure contact_hold.")
        if mode == "contact_hold" and self._contact_reader is None:
            raise RuntimeError(
                "contact_hold richiede contact_reader collegato alla forza reale del solver SOFA."
            )
        self.mode = mode
        if mode == "manual":
            self.u_target = self.u
        self._cycle_direction = 1
        self._contact_integral = 0.0
        self._contact_settle_elapsed = 0.0
        self._contact_eval_elapsed = 0.0
        self._contact_eval_forces = []
        self.contact_eval_started = False
        print(f"[TendonController] Modalità: {self.mode}")

    def _update_manual_command(self, raw_key: Any, key: str) -> None:
        if key in ("W", "UP", "ARROWUP") or raw_key == Key.uparrow:
            self.u_target = min(self.u_max, self.u_target + self.step_mm)
            self._pending_status = True
        elif key in ("S", "DOWN", "ARROWDOWN") or raw_key == Key.downarrow:
            self.u_target = max(0.0, self.u_target - self.step_mm)
            self._pending_status = True
        elif key == "R":
            self.u_target = 0.0
            self.delta_ls_prev = 0.0
            self._contact_integral = 0.0
            self._hysteresis_initialized = False
            self._pending_status = True
            print("[TendonController] Reset comando motore richiesto.")

    def _advance_manual(self, dt: float) -> None:
        """Follow the manual setpoint with a finite motor rate (avoids velocity spikes)."""
        max_delta = self.motor_rate * dt
        error = self.u_target - self.u
        self.u += max(-max_delta, min(max_delta, error))

    def _advance_free_cycle(self, dt: float) -> None:
        self.u += self._cycle_direction * self.cycle_speed * dt
        if self.u >= self.u_max:
            self.u = self.u_max
            self._cycle_direction = -1
        elif self.u <= 0.0:
            self.u = 0.0
            self._cycle_direction = 1

    def _advance_contact_hold(self, dt: float, force_n: float, active: bool) -> None:
        error = self.contact_target_n - force_n

        # PI in spostamento: il segno contact_control_sign va verificato
        # con una prova statica (aumentare u deve aumentare la forza misurata).
        if active:
            candidate_integral = self._contact_integral + error * dt
            speed = self.contact_sign * (
                self.contact_kp * error + self.contact_ki * candidate_integral
            )
            speed = max(-self.contact_max_speed, min(self.contact_max_speed, speed))
            self.u = max(0.0, min(self.u_max, self.u + speed * dt))
            self._contact_integral = candidate_integral
        else:
            # Nessun contatto: avvicinamento lento e limitato.
            self.u = min(self.u_max, self.u + min(self.contact_max_speed, 0.2) * dt)
            self._contact_integral = 0.0

        in_band = active and abs(error) <= self.contact_tolerance_n
        if not self.contact_eval_started:
            if in_band:
                self._contact_settle_elapsed += dt
            else:
                self._contact_settle_elapsed = 0.0
            if self._contact_settle_elapsed >= self.contact_settle_s:
                self.contact_eval_started = True
                self._contact_eval_elapsed = 0.0
                self._contact_eval_forces = []
                print("[TendonController] Inizio finestra contact_hold di 5 s.")
        else:
            if not active:
                # La finestra è invalidata: deve essere riacquisito il contatto.
                self.contact_eval_started = False
                self._contact_settle_elapsed = 0.0
                self._contact_eval_elapsed = 0.0
                self._contact_eval_forces = []
                print("[TendonController] Contatto perso: finestra di valutazione azzerata.")
            else:
                self._contact_eval_elapsed += dt
                self._contact_eval_forces.append(force_n)
                if self._contact_eval_elapsed >= self.contact_eval_s:
                    fmin = min(self._contact_eval_forces)
                    fmax = max(self._contact_eval_forces)
                    fmean = sum(self._contact_eval_forces) / len(self._contact_eval_forces)
                    oscillation = ((fmax - fmin) / fmean * 100.0) if fmean > 0 else math.inf
                    print(
                        "[TendonController] contact_hold completato: "
                        f"Fmin={fmin:.5f} N, Fmax={fmax:.5f} N, "
                        f"Fmedia={fmean:.5f} N, oscillazione={oscillation:.2f}%."
                    )
                    self.set_mode("manual")

    # ------------------------------------------------------------------
    # Calcolo SEA + legge materiale
    # ------------------------------------------------------------------

    def _step_controller(self, dt: float) -> dict:
        raw_u1 = float(self._u1_reader())
        if self._u1_zero_raw is None:
            self._u1_zero_raw = raw_u1
        self.u1 = (raw_u1 - self._u1_zero_raw)

        # La velocità lato tendine determina il ramo Nitinol.
        u1_dot = (self.u1 - getattr(self, "_u1_prev", self.u1)) / dt
        self._u1_prev = self.u1

        # Aggiornamento legge materiale / FEM, se fornito da Annalisa.
        if self.nitinol_updater is not None:
            material_state = self.nitinol_updater.update(
                u1_mm=self.u1, dt_s=dt, u1_dot_mm_s=u1_dot
            )
            f_h_mat_signed = float(material_state.hysteresis_force_n)
            young_mpa = float(material_state.young_current_mpa)
            material_phase = str(material_state.phase)
        else:
            # Fallback matematico coerente con controllo.py; non aggiorna il FEM.
            f_h_mat_signed = self.material_hyst_n * math.tanh(
                u1_dot / self.material_hyst_scale
            )
            young_mpa = math.nan
            material_phase = "not_connected"

        self.delta_ls = max(0.0, self.u - self.u1)
        self.v_spring = (self.delta_ls - self.delta_ls_prev) / dt

        deadband = float(_cfg(self.config, "sea", "phase_vel_deadband_mm_s", 0.05))
        if self.v_spring > deadband:
            self.direction = 1
            self._hysteresis_initialized = True
        elif self.v_spring < -deadband:
            self.direction = -1
            self._hysteresis_initialized = True

        # Stato iniziale neutro: nessun precarico isteretico al primo frame.
        # Dopo il primo moto, il ramo resta memorizzato anche durante hold.
        # L'isteresi materiale è già firmata dalla tanh di NitinolMaterialLaw.
        f_h_spring_signed = (
            self.direction * self.fh_spring if self._hysteresis_initialized else 0.0
        )
        f_hyst_total = f_h_spring_signed + f_h_mat_signed

        # Convenzione: c*v_spring è la forza resistente nella richiesta di trazione.
        f_visc_equiv = self.damping_c * self.v_spring
        t_raw = self.k_spring * self.delta_ls + f_visc_equiv + f_hyst_total
        self.t_tendon = min(self.t_max, max(0.0, t_raw))

        self._write_actuator_value(self.t_tendon)
        self.delta_ls_prev = self.delta_ls
        self.time_s += dt

        force_contact_n, contact_active = self._read_contact()
        x, y, z = self._read_tip()
        if self._tip_y0 is None:
            self._tip_y0 = y
        delta_y = y - self._tip_y0

        row = {
            "time_s": self.time_s,
            "scenario": self.mode,
            "k_N_mm": self.k_spring,
            "c_Ns_mm": self.damping_c,
            "Fh_spring_N": f_h_spring_signed,
            "Fh_material_N": f_h_mat_signed,
            "direction": self.direction,
            "u_mm": self.u,
            "delta_l_cable_mm": self.u1,
            "delta_Ls_mm": self.delta_ls,
            "T_tendon_N": self.t_tendon,
            "tip_x_mm": x,
            "tip_y_mm": y,
            "tip_z_mm": z,
            "delta_Y_mm": delta_y,
            "contact_normal_N": force_contact_n,
            "contact_force_mN": 1000.0 * force_contact_n,
            "contact_active": contact_active,
            "mode": self.mode,
            "run_id": str(_cfg(self.config, "logging", "run_id", "manual")),
            "young_modulus_MPa": young_mpa,
            "nitinol_phase": material_phase,
            "delta_Ls_dot_mm_s": self.v_spring,
        }

        if self.logger is not None:
            if hasattr(self.logger, "log"):
                self.logger.log(row)
            elif callable(self.logger):
                self.logger(row)

        self._last_row = row
        return row

    # ------------------------------------------------------------------
    # Callback SOFA
    # ------------------------------------------------------------------

    def onKeypressedEvent(self, event: Any) -> None:
        raw_key = event["key"]
        key = str(raw_key).upper()

        if key == "1":
            self.set_mode("manual")
        elif key == "2":
            self.set_mode("free_cycle")
        elif key == "3":
            try:
                self.set_mode("contact_hold")
            except RuntimeError as exc:
                print(f"[TendonController] {exc}")
        elif self.mode == "manual":
            self._update_manual_command(raw_key, key)

    def onAnimateBeginEvent(self, event: Any) -> None:
        dt = self._get_dt(event)

        # Legge contatto per il PI prima di aggiornare il comando.
        if self.mode == "manual":
            self._advance_manual(dt)
        elif self.mode == "free_cycle":
            self._advance_free_cycle(dt)
        elif self.mode == "contact_hold":
            force_n, active = self._read_contact()
            self._advance_contact_hold(dt, force_n, active)

        self._step_controller(dt)

    def onAnimateEndEvent(self, event: Any) -> None:
        if self._pending_status:
            row = getattr(self, "_last_row", {})
            print(
                "[TendonController] "
                f"mode={self.mode} | u={self.u:.3f} mm | "
                f"T={self.t_tendon:.4f} N | "
                f"DeltaLs={self.delta_ls:.4f} mm | "
                f"punta=({row.get('tip_x_mm', math.nan):.3f}, "
                f"{row.get('tip_y_mm', math.nan):.3f}, "
                f"{row.get('tip_z_mm', math.nan):.3f}) mm"
            )
            self._pending_status = False
