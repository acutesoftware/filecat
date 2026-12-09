from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from filecat.catalog import connect
from filecat.runner import run_command


@dataclass
class Context:
    path: Path
    config: dict
    folder: Path
    commands: object
    config_path: Path | None = None
    asset_dir: Path | None = None

    @property
    def work_folder(self):
        return self.asset_dir or self.folder

    def open(self):
        return closing(connect(self.path))

    def query(self, sql, args=()):
        with self.open() as db:
            return [dict(row) for row in db.execute(sql, args)]

    def submit(self, callback, *, label='FileCat action'):
        def command(cancel, emit):
            with self.open() as db:
                return callback(db, cancel, emit)
        return self.commands.start(command, label=label)

    def operation(self, name, parameters):
        def command(db, cancel, emit):
            options = {'exclude_output_dir': self.folder} if self.work_folder != self.folder else {}
            return run_command(db,self.config,self.work_folder,name,parameters,cancel,emit,**options)
        return command

