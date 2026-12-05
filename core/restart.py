#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
WALL-E Control System - Application restart
When launch.sh runs the app it sets DROIDDECK_SUPERVISED and relaunches
main.py whenever the app exits with RESTART_EXIT_CODE. The relaunch then
happens inside the process Steam started, so Steam keeps treating DroidDeck
as running. Started any other way, the app re-executes itself on exit.

While the old instance closes and the new one starts, a bridge window
(core.restart_bridge) keeps a DroidDeck window on screen so Steam's Game Mode
doesn't decide the game has ended. The new instance removes BRIDGE_MARKER
once its splash is showing, which closes the bridge.

The process leaves through exit_process(), which skips Python and Qt teardown:
that teardown can crash (segfault), and a crash replaces the exit code, so
launch.sh would never see RESTART_EXIT_CODE.
"""

import logging
import os
import subprocess
import sys
import tempfile
from pathlib import Path

RESTART_EXIT_CODE = 75
SUPERVISOR_ENV = "DROIDDECK_SUPERVISED"
BRIDGE_MARKER = os.path.join(tempfile.gettempdir(), "droiddeck_restart_bridge")
APP_ROOT = Path(__file__).resolve().parent.parent

_restart_requested = False
_relaunch_argv = None


def is_supervised() -> bool:
    return os.environ.get(SUPERVISOR_ENV) == "1"


def prepare_restart():
    """Mark the app for restart; the caller then closes the main window as normal"""
    global _restart_requested, _relaunch_argv
    if _restart_requested:
        return
    _restart_requested = True
    _start_bridge()
    if not is_supervised():
        _relaunch_argv = [sys.executable] + list(getattr(sys, "orig_argv", [sys.executable] + sys.argv)[1:])


def restart_exit_code(code: int) -> int:
    """Exit code main.py should return: the restart code when launch.sh will relaunch the app"""
    if _restart_requested and is_supervised():
        return RESTART_EXIT_CODE
    return code


def _start_bridge():
    """Show the restart bridge window in its own process; it outlives this one."""
    try:
        Path(BRIDGE_MARKER).touch()
        subprocess.Popen([sys.executable, "-m", "core.restart_bridge", BRIDGE_MARKER],
                         cwd=str(APP_ROOT), start_new_session=True)
    except Exception as e:
        print(f"Restart bridge window not started: {e}")


def bridge_done():
    """Called once the new instance's splash is showing: lets the bridge window close."""
    try:
        os.remove(BRIDGE_MARKER)
    except OSError:
        pass


def exit_process(code: int):
    """Flush output and leave immediately with code, relaunching first when unsupervised."""
    try:
        logging.shutdown()
    except Exception:
        pass
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except Exception:
            pass
    if _relaunch_argv:
        _exec_relaunch(_relaunch_argv)
    os._exit(code)


def _exec_relaunch(argv):
    try:
        os.execv(sys.executable, argv)
    except Exception as e:
        print(f"Restart failed, please start DroidDeck manually: {e}")
