"""Ending the server in order. The first Ctrl+C (or SIGTERM, as from Docker) asks every run, recording and exploration to
stop and waits until each has really ended, however long that takes: only a run's own worker saves its result. A thread
cannot be ended from outside, so nothing is given up after a time limit; people are told what is still open instead.
Ctrl+C again ends the whole program at once: then no worker is left that could act, and the next start marks the runs."""
from __future__ import annotations

import asyncio
import os
import signal
import threading
import time
from contextlib import asynccontextmanager, contextmanager

WARN_EVERY = 60          # seconds
FORCED = (b"\nTest Buddy was ended before everything was closed. Runs that were not finished are shown as an error after "
          b"the next start. A phone may stay in use for some minutes.\n")


class Shutdown:
    def __init__(self, manager, recorder, explorer):
        self.manager, self.recorder, self.explorer = manager, recorder, explorer
        self.begun = False
        self._begin = threading.Event()
        self._asked = threading.Event()                  # everything was asked to stop
        self._over = threading.Event()
        self._recording: threading.Thread | None = None

    def begin(self) -> None:
        """Safe in a signal handler: it only wakes the thread that lifespan() started."""
        if not self.begun:
            self.begun = True
            self._begin.set()

    def _work(self) -> None:
        self._begin.wait()
        self.manager.close()
        self.explorer.close()
        self.recorder.closing = True                     # before the thread: no new recording from here on
        self._recording = threading.Thread(target=self._close_recording, daemon=True, name="close-recording")
        self._recording.start()                          # its own thread: it waits for the recorder's current action
        self._asked.set()
        if self._over.wait(0.5):
            return
        print(f"Stopping Test Buddy. Waiting for: {self._waiting()}. (Ctrl+C again ends it at once, which can leave a "
              "phone in use.)", flush=True)
        begun = time.monotonic()
        while not self._over.wait(WARN_EVERY):
            print(f"Still stopping after {round(time.monotonic() - begun)} seconds. Not closed yet: {self._waiting()}. "
                  "Test Buddy waits until this has ended. (Ctrl+C again ends it at once.)", flush=True)

    def _close_recording(self) -> None:
        try:
            problem = self.recorder.stop()
        except Exception as e:
            problem = f"closing it failed ({type(e).__name__}), so its browser or device may still be open"
        if problem:
            print(f"The recording: {problem}", flush=True)

    def left(self) -> list[str]:
        """What has not ended yet."""
        left = [f"run {i}" for i in sorted(self.manager.unfinished())]
        if self._recording and self._recording.is_alive():
            left.append("the recording")
        if self.explorer.thread and self.explorer.thread.is_alive():
            left.append("the AI exploration")
        if not left:                                     # what a finished run or recording could not close
            if any(t.name == "web-driver" for t in threading.enumerate()):
                left.append("a browser that does not answer")
            if self.manager.busy():
                left.append("a phone whose session may still be open")
        return left

    def _waiting(self) -> str:
        return ", ".join(self.left()) or "an answer to a page"

    @contextmanager
    def _signals(self):
        """Hear Ctrl+C and SIGTERM first, then pass them on to the web server, which stops listening."""
        if threading.current_thread() is not threading.main_thread():     # tests: only the main thread may
            yield
            return
        names = [s for s in ("SIGINT", "SIGTERM", "SIGBREAK") if hasattr(signal, s)]
        before = {getattr(signal, n): signal.getsignal(getattr(signal, n)) for n in names}

        def heard(sig, frame):
            if self.begun:
                if sig != signal.SIGTERM:                # Docker follows a SIGTERM with a kill of its own
                    os.write(2, FORCED)
                    os._exit(130)
                return
            self.begin()
            if callable(before[sig]):
                before[sig](sig, frame)
        for sig in before:
            signal.signal(sig, heard)
        try:
            yield
        finally:
            for sig, handler in before.items():
                signal.signal(sig, handler)

    @asynccontextmanager
    async def lifespan(self, app):
        """The server ends (and gives back the data folder) only after this has returned."""
        threading.Thread(target=self._work, daemon=True, name="shutdown").start()
        with self._signals():
            yield
            self.begin()
            while not self._asked.is_set() or self.left():
                await asyncio.sleep(0.1)
            self._over.set()
