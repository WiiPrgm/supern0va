"""Run long operations (building / writing a bank) off the GUI thread, with a progress dialog."""
import traceback
from PySide6.QtCore import QThread, Signal, Qt
from PySide6.QtWidgets import QProgressDialog


class Job(QThread):
    progress = Signal(object, object, str)     # done, total (Python ints: banks exceed 32 bits), label
    message = Signal(str)
    done = Signal(object)
    failed = Signal(str)

    def __init__(self, fn):
        super().__init__()
        self.fn, self.cancel = fn, False

    def run(self):
        try:
            self.done.emit(self.fn(self))
        except BaseException as e:             # backend code may raise SystemExit
            msg = str(e) or e.__class__.__name__
            if not isinstance(e, (SystemExit, KeyboardInterrupt)) and e.__class__.__name__ not in ("Abort",):
                msg += "\n" + traceback.format_exc(limit=3)
            self.failed.emit(msg)


def run_job(win, title, fn, on_done=None):
    """fn(job) runs in a thread; use job.progress.emit / job.message.emit / job.cancel."""
    if getattr(win, "busy", False):
        win.log("[busy] another long operation is running")
        return None
    dlg = QProgressDialog(title, "Cancel", 0, 1000, win)
    dlg.setWindowTitle(title); dlg.setWindowModality(Qt.WindowModal); dlg.setMinimumDuration(0)
    dlg.setAutoClose(False); dlg.setAutoReset(False)
    job = Job(fn)
    win.busy = True

    def prog(done, total, label):
        dlg.setValue(int(done * 1000 / total) if total else 0)
        dlg.setLabelText("%s: %.1f / %.1f MB" % (label, done / 1e6, total / 1e6))

    def finish(result=None, error=None):
        win.busy = False
        dlg.close()
        if error:
            win.log("[error] %s: %s" % (title, error))
        elif on_done:
            on_done(result)
        win._jobs.discard(job)

    job.progress.connect(prog)
    job.message.connect(win.log)
    job.done.connect(lambda r: finish(r))
    job.failed.connect(lambda e: finish(error=e))
    dlg.canceled.connect(lambda: setattr(job, "cancel", True))
    win._jobs = getattr(win, "_jobs", set()); win._jobs.add(job)
    job.start()
    return job
