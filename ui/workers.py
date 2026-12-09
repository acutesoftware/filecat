import logging
from threading import Event

from PySide6.QtCore import QObject, QRunnable, QSize, Qt, QThread, Signal
from PySide6.QtGui import QImage, QImageReader

from filecat.runner import Cancelled
from filecat.images import stored_preview


class PreviewSignals(QObject):
    loaded = Signal(int, QImage)


class PreviewLoader(QRunnable):
    def __init__(self, request, row, folder, bounds):
        super().__init__()
        self.request, self.row, self.folder, self.bounds = request, row, folder, bounds
        self.signals = PreviewSignals()

    def run(self):
        image = QImage()
        try:
            path = stored_preview(self.row, self.folder, self.bounds)
            reader = QImageReader(str(path), b'jpeg')
            dimensions = reader.size()
            if dimensions.isValid() and dimensions.width() <= 9999 and dimensions.height() <= 9999:
                dimensions.scale(QSize(540, 600), Qt.AspectRatioMode.KeepAspectRatio)
                reader.setScaledSize(dimensions)
                image = reader.read()
        except (OSError, ValueError):
            pass
        self.signals.loaded.emit(self.request, image)


class CommandThread(QThread):
    progress = Signal(dict)
    succeeded = Signal(object)
    failed = Signal(str)

    def __init__(self, command, parent):
        super().__init__(parent)
        self.command = command
        self.cancel = Event()

    def run(self):
        try:
            self.succeeded.emit(self.command(self.cancel, self.progress.emit))
        except Cancelled:
            self.succeeded.emit('Stopped')
        except Exception as exc:
            # Traceback locations are useful without retaining provider responses or document contents.
            import traceback
            logging.error('Command failed (%s)\n%s', type(exc).__name__,
                          ''.join(traceback.format_tb(exc.__traceback__)))
            self.failed.emit(str(exc) if type(exc) is ValueError else
                             f'Operation failed ({type(exc).__name__}). See the application log.')


class Commands(QObject):
    progress = Signal(dict)
    succeeded = Signal(object)
    failed = Signal(str)
    busy = Signal(bool)
    stopping = Signal()
    notice = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.worker = None
        self.label = ''

    def start(self, command, *, label='FileCat action'):
        if self.worker is not None:
            return False
        self.label = label
        worker = self.worker = CommandThread(command, self)
        worker.progress.connect(self.progress)
        worker.succeeded.connect(self.succeeded)
        worker.failed.connect(self.failed)
        worker.finished.connect(self.finished)
        self.busy.emit(True)
        worker.start()
        return True

    def stop(self):
        if self.worker:
            self.worker.cancel.set()
            self.stopping.emit()

    def finished(self):
        worker, self.worker = self.worker, None
        worker.deleteLater()
        self.busy.emit(False)

