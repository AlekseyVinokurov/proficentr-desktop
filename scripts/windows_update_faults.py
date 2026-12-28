"""Faults for the isolated CI helper only. Never imported by the application."""
from contextlib import closing
import ctypes
from pathlib import Path
import sqlite3
import subprocess
import sys

from proficentr import updater


def inject_fault():
    work = Path(sys.argv[1]).parent
    # Expected failures must not wait for a desktop user in unattended CI.
    ctypes.windll.user32.MessageBoxW = lambda *args: 1
    if work.name.endswith("-interrupt"):
        rename = Path.rename

        def interrupt(path, target):
            if path.parent.name == "verified":
                (work / "interrupted").touch()
                raise OSError("Simulated interruption during directory switch")
            return rename(path, target)

        Path.rename = interrupt
    if work.name.endswith(("-startup", "-wrong-storage")):
        switch = updater.switch

        def fail_after_migration(install, staged, database, folder, *, safety):
            def launch(args, cwd, env):
                if work.name.endswith("-wrong-storage"):
                    return subprocess.Popen(args, cwd=cwd, env={**env, "PROFICENTR_DATA_DIR": str(work / "other")})
                # A transaction context alone leaves the Windows file handle open.
                with closing(sqlite3.connect(database)) as db, db:
                    db.execute("PRAGMA journal_mode=WAL")
                    db.execute("CREATE TABLE failed_migration(id INTEGER)")
                (work / "started").touch()
                return subprocess.Popen([args[0], "--update-probe", str(work / "absent.sqlite3")], cwd=cwd, env=env)

            switch(install, staged, database, folder, launch=launch, safety=safety)

        updater.switch = fail_after_migration


inject_fault()
