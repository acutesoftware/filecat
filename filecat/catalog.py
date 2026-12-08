import json
import logging
import os
import sqlite3
import unicodedata
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from time import monotonic

from jsonschema import Draft202012Validator
from PIL import Image

from .images import ImageSizes, resized_image
from .locations import read_config


LOG = logging.getLogger(__name__)
SCHEMA_VERSION = 9
IMAGES = {'.png', '.jpg', '.jpeg', '.gif', '.webp', '.bmp', '.tif', '.tiff', '.heic'}


def now():
    return datetime.now(timezone.utc).isoformat()


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def path_key(path):
    return Path(os.path.normcase(os.path.abspath(path))).as_posix()


def connect(path):
    db = sqlite3.connect(path)
    try:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys = ON')
        db.execute('PRAGMA temp_store = MEMORY')
        db.execute('PRAGMA journal_mode = WAL')
        version = db.execute('PRAGMA user_version').fetchone()[0]
        if version > SCHEMA_VERSION:
            raise ValueError(f'Catalog schema {version} is newer than supported version {SCHEMA_VERSION}')
        if version < 6:
            schema = Path(__file__).with_name('schema.sql').read_text(encoding='utf-8')
            upgrade_eligible = 'DROP VIEW IF EXISTS eligible_classifier;\n' if version < 2 else ''
            tables = {row['name'] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'")}
            columns = ({row['name'] for row in db.execute('PRAGMA table_info(file)')}
                       if 'file' in tables else set())
            additions = {
                'thumbnail': 'BLOB',
                'thumbnail_width': 'INTEGER CHECK (thumbnail_width IS NULL OR thumbnail_width > 0)',
                'thumbnail_height': 'INTEGER CHECK (thumbnail_height IS NULL OR thumbnail_height > 0)',
                'thumbnail_revision': 'INTEGER',
            }
            alter_file = (''.join(
                f'ALTER TABLE file ADD COLUMN {name} {definition};\n'
                for name, definition in additions.items() if name not in columns
            ) if 'file' in tables else '')
            migrate_thumbnails = ''
            if 'file_thumbnail' in tables:
                migrate_thumbnails = '''
                    UPDATE file SET
                        thumbnail = (SELECT thumbnail FROM file_thumbnail t WHERE t.file_id = file.file_id),
                        thumbnail_width = (SELECT width FROM file_thumbnail t WHERE t.file_id = file.file_id),
                        thumbnail_height = (SELECT height FROM file_thumbnail t WHERE t.file_id = file.file_id),
                        thumbnail_revision = (SELECT file_revision FROM file_thumbnail t WHERE t.file_id = file.file_id)
                    WHERE EXISTS (SELECT 1 FROM file_thumbnail t WHERE t.file_id = file.file_id);
                    DROP TABLE file_thumbnail;
                '''
            db.executescript(f'''BEGIN IMMEDIATE;
                DROP VIEW IF EXISTS u_image_thumbnails;
                DROP VIEW IF EXISTS u_file_tags;
                {upgrade_eligible}{alter_file}{migrate_thumbnails}{schema}
                INSERT OR IGNORE INTO catalog_configuration
                    SELECT 1 WHERE EXISTS (SELECT 1 FROM folder_group)
                        OR EXISTS (SELECT 1 FROM classifier) OR EXISTS (SELECT 1 FROM tag);
                PRAGMA user_version = 6;
                COMMIT;''')
        if version < SCHEMA_VERSION:
            base_schema = Path(__file__).with_name('schema.sql').read_text(encoding='utf-8')
            gui_schema = Path(__file__).with_name('gui_schema.sql').read_text(encoding='utf-8')
            db.executescript(f'''BEGIN IMMEDIATE;
                DROP VIEW IF EXISTS eligible_classifier;
                {base_schema}
                {gui_schema}
                PRAGMA user_version = {SCHEMA_VERSION};
                COMMIT;''')
    except Exception:
        db.close()
        raise
    return db


@contextmanager
def transaction(db):
    with db:
        db.execute('BEGIN IMMEDIATE')
        yield


def tag_key(name):
    key = ' '.join(unicodedata.normalize('NFKC', name).casefold().split())
    if not key:
        raise ValueError('Tag names must contain non-whitespace characters')
    return key


def resolve_tag(db, name, create=False):
    key = tag_key(name)
    alias = db.execute('SELECT tag_id FROM tag_alias WHERE alias_key = ?', (key,)).fetchone()
    if alias:
        return alias['tag_id']
    if create:
        db.execute('INSERT INTO tag (tag_key, display_name) VALUES (?, ?) ON CONFLICT DO NOTHING',
                   (key, ' '.join(name.split())))
    row = db.execute('SELECT tag_id FROM tag WHERE tag_key = ?', (key,)).fetchone()
    return row['tag_id'] if row else None


def initial_versions(db):
    return dict(db.execute('''SELECT m.file_type, c.current_version_id
        FROM file_type_classifier m JOIN classifier c USING (classifier_id)
        WHERE m.is_initial_tagger = 1 AND c.enabled = 1''').fetchall())


def configure(db, path, config=None, *, if_unconfigured=False):
    if config is None:
        config = read_config(path)
    with transaction(db):
        if if_unconfigured and db.execute('SELECT 1 FROM catalog_configuration').fetchone():
            return
        old_versions = initial_versions(db)
        routes = db.execute('SELECT * FROM folder_route').fetchall()
        db.execute('UPDATE folder_group SET enabled = 0')
        db.execute('UPDATE classifier SET enabled = 0')
        db.execute('DELETE FROM folder_group_path')
        db.execute('DELETE FROM file_type_classifier')
        db.execute('DELETE FROM classifier_required_tag')
        db.execute('DELETE FROM tag_alias')

        for name, aliases in config.get('tags', {}).items():
            tag_id = resolve_tag(db, name, create=True)
            for alias in aliases:
                key = tag_key(alias)
                if key == tag_key(name):
                    continue
                if db.execute('SELECT 1 FROM tag WHERE tag_key = ?', (key,)).fetchone():
                    raise ValueError(f'Alias {alias!r} is already a canonical tag')
                db.execute('INSERT INTO tag_alias VALUES (?, ?)', (key, tag_id))

        for order, group in enumerate(config.get('folder_groups', [])):
            group_id = db.execute('''INSERT INTO folder_group (name, enabled, sort_order)
                VALUES (?, ?, ?) ON CONFLICT (name) DO UPDATE SET
                enabled = excluded.enabled, sort_order = excluded.sort_order RETURNING group_id''',
                (group['name'], group.get('enabled', True), group.get('sort_order', order))).fetchone()[0]
            db.executemany('INSERT INTO folder_group_path VALUES (?, ?, ?)', (
                (group_id, path_key(path.parent / root['path']).rstrip('/') + '/',
                 root.get('recursive', True)) for root in group['paths']
            ))

        for definition in config.get('classifiers', []):
            configure_classifier(db, definition)
        db.executemany('''INSERT INTO folder_route
            SELECT ?,?,?,? WHERE EXISTS(SELECT 1 FROM folder_group_path WHERE group_id=? AND root_path=?)''',
            ((*row, row['group_id'], row['root_path']) for row in routes))
        new_versions = initial_versions(db)
        if old_versions != new_versions:
            file_types = db.execute('SELECT DISTINCT file_type FROM file').fetchall()
            db.executemany("UPDATE file SET llm_tags_done = 'N' WHERE file_type = ?", (
                (file_type,) for file_type, in file_types
                if old_versions.get(file_type, old_versions.get('*')) !=
                new_versions.get(file_type, new_versions.get('*'))
            ))
        db.execute('INSERT OR IGNORE INTO catalog_configuration VALUES (1)')


def configure_classifier(db, definition):
    name = definition['name']
    method = definition['method']
    body = definition['prompt_or_handler']
    schema = definition['output_schema']
    Draft202012Validator.check_schema(schema)
    if method == 'rule':
        Draft202012Validator(schema).validate(json.loads(body))
    version_no = definition['version']
    if type(version_no) is not int or version_no < 1:
        raise ValueError(f'{name}: version must be a positive integer')
    classifier = db.execute('''INSERT INTO classifier (name, method, enabled)
        VALUES (?, ?, ?) ON CONFLICT (name) DO UPDATE SET enabled = excluded.enabled
        RETURNING classifier_id, method''', (name, method, definition.get('enabled', True))).fetchone()
    classifier_id = classifier['classifier_id']
    if method != classifier['method']:
        raise ValueError(f'{name}: use a new classifier name to change its method')
    values = (body, encode(schema))
    db.execute('''INSERT INTO classifier_version
        (classifier_id, version_no, prompt_or_handler, output_schema_json)
        VALUES (?, ?, ?, ?) ON CONFLICT (classifier_id, version_no) DO NOTHING''',
        (classifier_id, version_no, *values))
    version = db.execute('''SELECT classifier_version_id, prompt_or_handler, output_schema_json
        FROM classifier_version WHERE classifier_id = ? AND version_no = ?''',
        (classifier_id, version_no)).fetchone()
    if tuple(version)[1:] != values:
        raise ValueError(f'{name}: increment version to change the prompt, handler, or schema')
    db.execute('UPDATE classifier SET current_version_id = ? WHERE classifier_id = ?',
               (version['classifier_version_id'], classifier_id))

    initial = definition.get('initial_tagger', False)
    required = definition.get('required_tags', [])
    if initial and required:
        raise ValueError(f'{name}: an initial tagger cannot require tags')
    db.executemany('INSERT INTO file_type_classifier VALUES (?, ?, ?)', (
        (file_type, classifier_id, initial) for file_type in definition['file_types']
    ))
    db.executemany('INSERT INTO classifier_required_tag VALUES (?, ?)', (
        (classifier_id, tag_id) for tag_id in {resolve_tag(db, item, create=True) for item in required}
    ))


def groups(db, names):
    enabled = list(db.execute('SELECT * FROM folder_group WHERE enabled = 1 ORDER BY sort_order, group_id'))
    missing = set(names) - {group['name'] for group in enabled}
    if missing:
        raise ValueError('Unknown or disabled folder groups: ' + ', '.join(sorted(missing)))
    return [group['group_id'] for group in enabled if not names or group['name'] in names]


def scan(db, group_ids, check_time=lambda: None, output_dir=None, thumbnail_size=ImageSizes().thumbnail,
         progress=lambda event: None):
    scanned = set()
    count = 0
    database = db.execute('PRAGMA database_list').fetchone()['file']
    excluded = {path_key(database + suffix) for suffix in ('', '-wal', '-shm')} if database else set()
    output_prefix = path_key(output_dir).rstrip('/') + '/' if output_dir else None
    for group_id in group_ids:
        for root, recursive in db.execute('SELECT root_path, recursive FROM folder_group_path WHERE group_id = ?',
                                          (group_id,)).fetchall():
            if (root, recursive) not in scanned:
                progress({'type': 'scan_started', 'root': root})
                # Explicit source subfolders may sit alongside the catalog in PROD_FOLDER.
                explicit_input = output_prefix and root.startswith(output_prefix) and root != output_prefix
                skip_prefix = None if explicit_input else output_prefix
                count += scan_root(db, root, recursive, excluded, check_time, skip_prefix, progress)
                scanned.add((root, recursive))
    refresh_thumbnails(db, group_ids, thumbnail_size, check_time)
    return count


def refresh_thumbnails(db, group_ids, size, check_time):
    width, height = size
    after = 0
    while group_ids:
        files = db.execute('''SELECT f.file_id, f.path, f.file_revision, f.size_bytes, f.modified_at
            FROM file f
            WHERE f.file_id > ? AND f.is_present = 1 AND f.file_type = 'image'
              AND (f.thumbnail IS NULL OR f.thumbnail_revision != f.file_revision
                   OR f.thumbnail_width != ? OR f.thumbnail_height != ?)
              AND EXISTS (SELECT 1 FROM file_group g WHERE g.file_id = f.file_id
                          AND g.group_id IN (SELECT value FROM json_each(?)))
            ORDER BY f.file_id LIMIT 128''', (after, width, height, encode(group_ids))).fetchall()
        if not files:
            break
        after = files[-1]['file_id']
        for file_id, filename, revision, file_size, modified_at in files:
            check_time()
            path = Path(filename)
            try:
                thumb = resized_image(path, size, thumbnail=True)
                stat = path.stat()
                if (stat.st_size, stat.st_mtime_ns) != (file_size, modified_at):
                    continue
            except (OSError, Image.DecompressionBombError) as exc:
                LOG.warning('Could not create thumbnail for %s: %s', path, exc)
                continue
            with transaction(db):
                db.execute('''UPDATE file SET thumbnail_width = ?, thumbnail_height = ?,
                        thumbnail = ?, thumbnail_revision = file_revision
                    WHERE file_id = ? AND file_revision = ? AND is_present = 1''',
                    (width, height, thumb, file_id, revision))


def scan_root(db, root, recursive, excluded, check_time, output_prefix, progress=lambda event: None):
    seen_at = now()
    complete = True
    count = 0
    directories = [root]
    next_progress = 0
    with transaction(db):
        while db.execute('SELECT 1 FROM file WHERE last_seen_at = ? LIMIT 1', (seen_at,)).fetchone():
            seen_at = (datetime.fromisoformat(seen_at) + timedelta(microseconds=1)).isoformat()
        while directories:
            directory = directories.pop()
            check_time()
            if output_prefix and (path_key(directory).rstrip('/') + '/').startswith(output_prefix):
                continue
            try:
                with os.scandir(directory) as entries:
                    for entry in entries:
                        check_time()
                        if entry.is_symlink() or entry.is_junction():
                            continue
                        if recursive and entry.is_dir(follow_symlinks=False):
                            directories.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            file_path = path_key(entry.path)
                            if file_path not in excluded:
                                record_file(db, file_path, entry.stat(follow_symlinks=False), seen_at)
                                count += 1
                                tick = monotonic()
                                if tick >= next_progress:
                                    progress({'type': 'scan_progress', 'root': root, 'path': file_path, 'count': count})
                                    next_progress = tick + 1
            except OSError as exc:
                complete = False
                LOG.warning('Could not finish scanning %s: %s', directory, exc)
        if complete:
            db.execute('''UPDATE file SET is_present = 0
                WHERE is_present = 1 AND last_seen_at != ? AND substr(path, 1, length(?)) = ?
                  AND (? OR instr(substr(path, length(?) + 1), '/') = 0)
                  AND (? IS NULL OR substr(path, 1, length(?)) != ?)''',
                (seen_at, root, root, recursive, root, output_prefix, output_prefix, output_prefix))
    return count


def record_file(db, path, stat, seen_at):
    suffix = Path(path).suffix.lower()
    file_type = 'image' if suffix in IMAGES else suffix.lstrip('.') or 'file'
    db.execute('''INSERT INTO file (path, file_type, size_bytes, modified_at, last_seen_at)
        VALUES (?, ?, ?, ?, ?) ON CONFLICT (path) DO UPDATE SET
          file_type = excluded.file_type, size_bytes = excluded.size_bytes,
          modified_at = excluded.modified_at, last_seen_at = excluded.last_seen_at, is_present = 1,
          file_revision = file.file_revision + (file.is_present = 0 OR file.file_type != excluded.file_type
            OR file.size_bytes != excluded.size_bytes OR file.modified_at != excluded.modified_at),
          llm_tags_done = CASE WHEN file.is_present = 0 OR file.file_type != excluded.file_type
            OR file.size_bytes != excluded.size_bytes OR file.modified_at != excluded.modified_at
            THEN 'N' ELSE file.llm_tags_done END''',
        (path, file_type, stat.st_size, stat.st_mtime_ns, seen_at))
