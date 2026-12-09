
import Sofa
from Sofa.constants import Key

class TendonController(Sofa.Core.Controller):
    """
    Controller manuale del tendine per la Fase 1.

    W / UP    : aumenta lo spostamento
    S / DOWN  : diminuisce lo spostamento
    R         : reset
    """

    def __init__(self, cable, tip, step_mm=0.35):
        super().__init__()

        # Riferimento al CableConstraint creato da Anna
        self.actuator = cable.aCableActuator

        # Riferimento alla punta del tubo FEM
        self.tip = tip

        # Parametri del controller
        self.u = 0.0
        self.step = step_mm

        # Gestione aggiornamento durante l'animazione
        self._pending_update = False
        self._status_pending = False

        # Spostamento iniziale
        self._update_cable()

        print("[TendonController] Controller inizializzato.")
        print(f"[TendonController] u = {self.u:.2f} mm")

    def _update_cable(self):
        """Aggiorna il valore del CableConstraint."""

        self.actuator.findData("value").value = [self.u]

    def _print_status(self):
        """Stampa spostamento e coordinate della punta FEM."""

        x, y, z = self.tip.get_position()

        print(
            f"[TendonController] "
            f"u = {self.u:.2f} mm | "
            f"Punta FEM: "
            f"X={x:.4f}, Y={y:.4f}, Z={z:.4f} mm"
        )

    def onKeypressedEvent(self, event):
        """Gestisce i comandi manuali da tastiera."""

        raw_key = event["key"]
        key = str(raw_key).upper()

        # AUMENTA lo spostamento: W oppure freccia SU
        if key in ("W", "UP", "ARROWUP") or raw_key == Key.uparrow:

            self.u += self.step
            self._pending_update = True
            self._status_pending = True

        # DIMINUISCE lo spostamento: S oppure freccia GIU
        elif key in ("S", "DOWN", "ARROWDOWN") or raw_key == Key.downarrow:

            self.u = max(0.0, self.u - self.step)
            self._pending_update = True
            self._status_pending = True

        # RESET
        elif key == "R":

            self.u = 0.0
            self._pending_update = True
            self._status_pending = True

            print("[TendonController] RESET richiesto.")

    def onAnimateBeginEvent(self, event):
        """
        Aggiorna il CableConstraint all'inizio
        del passo di animazione SOFA.
        """

        if self._pending_update:

            self._update_cable()
            self._pending_update = False

    def onAnimateEndEvent(self, event):
        """
        Stampa lo stato dopo il passo di simulazione.
        """

        if self._status_pending:

            self._print_status()
            self._status_pending = False