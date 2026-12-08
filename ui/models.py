from pathlib import Path

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QApplication, QStyle

from filecat.desktop import browse
from filecat.images import resized_image
from filecat.time_display import modified_time


class CatalogueModel(QAbstractTableModel):
    columns = [('path', 'Path'), ('file_type', 'Type'), ('size_bytes', 'Bytes'),
               ('modified_at', 'Modified'), ('llm_tags_done', 'Initial tags done'), ('tags', 'Tags')]

    def __init__(self, context):
        super().__init__()
        self.context = context
        self.rows = []
        self.filters = {}
        self.order = 'path'
        self.descending = False
        self.more = True
        self.thumbnails = False
        self.cache = None
        self.cache_limit = 0

    def reset(self, filters=None):
        self.beginResetModel()
        self.rows.clear()
        if filters is not None:
            self.filters = filters
        self.more = True
        self.endResetModel()
        self.fetchMore()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.columns)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.columns[section][1]

    def canFetchMore(self, parent=QModelIndex()):
        return not parent.isValid() and self.more

    def fetchMore(self, parent=QModelIndex()):
        if not self.canFetchMore(parent):
            return
        with self.context.open() as db:
            rows = browse(db, self.filters, self.order, self.descending, len(self.rows))
        self.more = len(rows) == 200
        if rows:
            self.beginInsertRows(QModelIndex(), len(self.rows), len(self.rows)+len(rows)-1)
            self.rows.extend(rows)
            self.endInsertRows()

    def sort(self, column, order=Qt.SortOrder.AscendingOrder):
        if 0 <= column < 5:
            self.order = self.columns[column][0]
            self.descending = order == Qt.SortOrder.DescendingOrder
            self.reset()

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row = self.rows[index.row()]
        key = self.columns[index.column()][0]
        if role == Qt.ItemDataRole.ToolTipRole:
            return row['path']
        if role == Qt.ItemDataRole.DecorationRole and key == 'path' and self.thumbnails:
            return self.thumbnail(row)
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if key == 'modified_at':
            return modified_time(row[key]).strftime('%Y-%m-%d %H:%M:%S %Z')
        if key == 'path' and self.thumbnails:
            return Path(row[key]).name
        return row[key]

    def thumbnail(self, row):
        missing = QApplication.style().standardIcon(QStyle.StandardPixmap.SP_MessageBoxWarning)
        if row['file_type'] != 'image' or not row['is_present']:
            return missing if not row['is_present'] else QApplication.style().standardIcon(QStyle.StandardPixmap.SP_FileIcon)
        filename = f"{row['file_id']}-{row['file_revision']}.png"
        try:
            if not Path(row['path']).is_file():
                return missing
            cache = self.cache / filename if self.cache else None
            pixmap = QPixmap(str(cache)) if cache and cache.is_file() else QPixmap()
            if pixmap.isNull():
                with self.context.open() as db:
                    blob = db.execute('SELECT thumbnail FROM u_image_thumbnails WHERE file_id=?',
                                      (row['file_id'],)).fetchone()
                data = blob[0] if blob else resized_image(row['path'], (128,128), thumbnail=True)
                pixmap.loadFromData(data)
                if cache and len(data) <= self.cache_limit:
                    cache.parent.mkdir(parents=True, exist_ok=True)
                    cache.write_bytes(data)
                    entries = sorted(((p.stat(), p) for p in cache.parent.glob('*.png')
                                      if p.stem.replace('-', '').isdigit()),
                                     key=lambda item: item[0].st_mtime_ns)
                    total = sum(stat.st_size for stat, _ in entries)
                    for stat, entry in entries:
                        if total <= self.cache_limit:
                            break
                        entry.unlink()
                        total -= stat.st_size
            return pixmap.scaled(128,128,Qt.AspectRatioMode.KeepAspectRatio)
        except (OSError, ValueError):
            return missing

