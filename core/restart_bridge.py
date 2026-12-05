#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
WALL-E Control System - Restart bridge window

Started by the app just before it closes for a restart. It shows the shutdown
splash with "Restarting DroidDeck..." until the new instance's startup splash
is up, so there is always a DroidDeck window on screen and Steam's Game Mode
keeps treating the game as running. The new instance signals it is up by
removing the marker file; the bridge also gives up after BRIDGE_TIMEOUT_S.

    python -m core.restart_bridge <marker file>
"""

import os
import sys
import time

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication

BRIDGE_TIMEOUT_S = 60.0
POLL_MS = 200


def main(marker: str) -> int:
    app = QApplication(sys.argv)

    from widgets.splash_screen import DroidDeckShutdownSplash

    class RestartSplash(DroidDeckShutdownSplash):
        def _start_audio(self):
            pass

    splash = RestartSplash()
    splash.status_text = "Restarting DroidDeck..."
    splash.show()
    splash.raise_()
    splash.activateWindow()

    started = time.monotonic()

    def check():
        if not os.path.exists(marker) or time.monotonic() - started > BRIDGE_TIMEOUT_S:
            splash.close()
            app.quit()

    timer = QTimer()
    timer.timeout.connect(check)
    timer.start(POLL_MS)
    app.exec()
    try:
        os.remove(marker)
    except OSError:
        pass
    sys.stdout.flush()
    os._exit(0)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("usage: python -m core.restart_bridge <marker file>")
        sys.exit(1)
    main(sys.argv[1])
