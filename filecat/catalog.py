import json
import logging
import os
import sqlite3
import unicodedata
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import monotonic

from jsonschema import Draft202012Validator
from PIL import Image

from .images import MANAGED_PREVIEW, ImageSizes, PREVIEW_DIRECTORY, image_assets, preview_name, preview_path
from .locations import read_config
from .processing import LOCK_NAME


LOG = logging.getLogger(__name__)
SCHEMA_VERSION = 10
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
        prepare_database(db)
    except Exception:
        db.close()
        raise
    return db


def prepare_database(db):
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
        preview_columns = {'llm_preview_path': 'TEXT', 'llm_preview_width': 'INTEGER',
                           'llm_preview_height': 'INTEGER', 'llm_preview_revision': 'INTEGER',
                           'preview_error': 'TEXT', 'preview_error_revision': 'INTEGER', 'preview_error_key': 'TEXT'}
        with transaction(db):
            if db.execute('PRAGMA user_version').fetchone()[0] >= SCHEMA_VERSION:
                return
            columns = {row['name'] for row in db.execute('PRAGMA table_info(file)')}
            for name, kind in preview_columns.items():
                if name not in columns:
                    db.execute(f'ALTER TABLE file ADD COLUMN {name} {kind}')
            db.execute('DROP VIEW IF EXISTS eligible_classifier')
            run_schema(db, base_schema)
            run_schema(db, gui_schema)
            if 'enabled' not in {row['name'] for row in db.execute('PRAGMA table_info(llm_provider)')}:
                db.execute('ALTER TABLE llm_provider ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0,1))')
            db.execute(f'PRAGMA user_version = {SCHEMA_VERSION}')


def run_schema(db, script):
    """Execute a schema script inside the caller's transaction."""
    statement = ''
    for line in script.splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            db.execute(statement)
            statement = ''
    if statement.strip():
        raise ValueError('Incomplete FileCat schema statement')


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


def configure(db, path, config=None, *, if_unconfigured=False, in_transaction=False):
    if config is None:
        config = read_config(path)
    with nullcontext() if in_transaction else transaction(db):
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
         progress=lambda event: None, *, sizes=None, exclude_output_dir=None):
    scanned = set()
    count = 0
    database = db.execute('PRAGMA database_list').fetchone()['file']
    excluded = {path_key(database + suffix) for suffix in ('', '-wal', '-shm')} if database else set()
    excluded_output = exclude_output_dir or output_dir
    output_prefix = path_key(excluded_output).rstrip('/') + '/' if excluded_output else None
    folder = asset_folder(db, output_dir)
    excluded.add(path_key(folder / LOCK_NAME))
    preview_prefix = path_key(folder / PREVIEW_DIRECTORY.parent).rstrip('/') + '/'
    secondary_assets = path_key(Path(excluded_output) / 'catalog-assets').rstrip('/') + '/' if excluded_output else None
    for group_id in group_ids:
        for root, recursive in db.execute('SELECT root_path, recursive FROM folder_group_path WHERE group_id = ?',
                                          (group_id,)).fetchall():
            if (root, recursive) not in scanned:
                progress({'type': 'scan_started', 'root': root})
                # Explicit source subfolders may sit alongside the catalog in PROD_FOLDER.
                explicit_input = output_prefix and root.startswith(output_prefix) and root != output_prefix
                skip_prefix = None if explicit_input else output_prefix
                count += scan_root(db, root, recursive, excluded, check_time, skip_prefix, progress,
                                   (preview_prefix, secondary_assets))
                scanned.add((root, recursive))
    refresh_image_assets(db, group_ids, sizes or ImageSizes(thumbnail=thumbnail_size), check_time, output_dir, progress)
    return count


def refresh_image_assets(db, group_ids, sizes, check_time=lambda: None, output_dir=None,
                         progress=lambda event: None, *, retry_failed=False, file_id=None):
    folder = asset_folder(db, output_dir)
    error_key = encode((sizes.thumbnail, sizes.initial))
    after = generated = failed = 0
    while group_ids:
        files = db.execute('''SELECT f.file_id, f.path, f.file_revision, f.size_bytes, f.modified_at,
                f.thumbnail IS NOT NULL AS has_thumb, f.thumbnail_revision, f.thumbnail_width, f.thumbnail_height,
                f.llm_preview_path, f.llm_preview_revision, f.llm_preview_width, f.llm_preview_height,
                f.preview_error_revision, f.preview_error_key
            FROM file f WHERE f.file_id > ? AND f.is_present = 1 AND f.file_type = 'image'
              AND (? IS NULL OR f.file_id = ?)
              AND EXISTS (SELECT 1 FROM file_group g WHERE g.file_id = f.file_id
                          AND g.group_id IN (SELECT value FROM json_each(?)))
            ORDER BY f.file_id LIMIT 128''', (after, file_id, file_id, encode(group_ids))).fetchall()
        if not files:
            break
        after = files[-1]['file_id']
        for row in files:
            check_time()
            file_id_value, revision = row['file_id'], row['file_revision']
            relative = preview_name(file_id_value, revision)
            absolute = preview_path(folder, relative)
            want_thumb = (not row['has_thumb'] or row['thumbnail_revision'] != revision
                          or (row['thumbnail_width'], row['thumbnail_height']) != sizes.thumbnail)
            want_preview = (row['llm_preview_revision'] != revision or row['llm_preview_path'] != relative
                            or (row['llm_preview_width'], row['llm_preview_height']) != sizes.initial
                            or not absolute.is_file())
            if not (want_thumb or want_preview):
                continue
            if not retry_failed and (row['preview_error_revision'], row['preview_error_key']) == (revision, error_key):
                if row['llm_preview_path'] is None or absolute.is_file() or row['llm_preview_path'] != relative:
                    continue
            progress({'type': 'preview_started', 'path': row['path']})
            path = Path(row['path'])
            try:
                thumb, jpeg = image_assets(path, sizes.thumbnail if want_thumb else None,
                                           sizes.initial if want_preview else None)
            except (OSError, ValueError, SyntaxError, Image.DecompressionBombError, Image.DecompressionBombWarning):
                message = 'Could not decode image safely'
                with transaction(db):
                    if source_matches(path, row):
                        failed += db.execute('''UPDATE file SET preview_error=?, preview_error_revision=?,
                            preview_error_key=? WHERE file_id=? AND file_revision=? AND is_present=1''',
                            (message, revision, error_key, file_id_value, revision)).rowcount
                LOG.warning('%s for %s', message, path)
                continue
            check_time()
            temp_path = None
            try:
                if want_preview:
                    absolute.parent.mkdir(parents=True, exist_ok=True)
                    with NamedTemporaryFile(dir=absolute.parent, prefix='.preview-', suffix='.tmp', delete=False) as temp:
                        temp_path = Path(temp.name)
                        temp.write(jpeg)
                check_time()
                with transaction(db):
                    current = db.execute('''SELECT llm_preview_path FROM file
                        WHERE file_id=? AND file_revision=? AND is_present=1''', (file_id_value, revision)).fetchone()
                    if current is None or not source_matches(path, row):
                        continue
                    if temp_path is not None:
                        temp_path.replace(absolute)
                    if want_thumb:
                        db.execute('''UPDATE file SET thumbnail=?, thumbnail_width=?, thumbnail_height=?,
                            thumbnail_revision=? WHERE file_id=?''', (thumb, *sizes.thumbnail, revision, file_id_value))
                    if want_preview:
                        db.execute('''UPDATE file SET llm_preview_path=?, llm_preview_width=?, llm_preview_height=?,
                            llm_preview_revision=? WHERE file_id=?''', (relative, *sizes.initial, revision, file_id_value))
                    db.execute('''UPDATE file SET preview_error=NULL, preview_error_revision=NULL,
                        preview_error_key=NULL WHERE file_id=?''', (file_id_value,))
                generated += 1
                old_preview = current[0]
                if want_preview and old_preview and old_preview != relative:
                    remove_old_preview(folder, file_id_value, old_preview)
            finally:
                if temp_path is not None:
                    temp_path.unlink(missing_ok=True)
    return {'previews_generated': generated, 'preview_failures': failed}


def source_matches(path, row):
    try:
        stat = path.stat()
        return (stat.st_size, stat.st_mtime_ns) == (row['size_bytes'], row['modified_at'])
    except OSError:
        return False


def remove_old_preview(folder, file_id, relative):
    try:
        path = preview_path(folder, relative)
        if path.name.startswith(f'{file_id}-'):
            path.unlink(missing_ok=True)
    except (OSError, ValueError):
        LOG.warning('Could not remove previous preview for file %s', file_id)


def cleanup_orphan_previews(db, folder, check_time=lambda: None):
    parent = Path(folder).resolve() / PREVIEW_DIRECTORY
    if parent.resolve() != parent:
        raise ValueError('Invalid managed preview directory')
    if not parent.is_dir():
        return 0
    referenced = {row[0] for row in db.execute('SELECT llm_preview_path FROM file WHERE llm_preview_path IS NOT NULL')}
    removed = 0
    for path in parent.iterdir():
        check_time()
        relative = (PREVIEW_DIRECTORY / path.name).as_posix()
        if (MANAGED_PREVIEW.fullmatch(path.name) and relative not in referenced
                and path.resolve() == path and path.is_file()):
            path.unlink()
            removed += 1
    return removed


def asset_folder(db, output_dir=None):
    if output_dir is not None:
        return Path(output_dir).resolve()
    database = db.execute('PRAGMA database_list').fetchone()['file']
    if not database:
        raise ValueError('Image preview generation requires an output folder')
    return Path(database).parent


def scan_root(db, root, recursive, excluded, check_time, output_prefix, progress=lambda event: None,
              managed_prefixes=()):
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
            current_prefix = path_key(directory).rstrip('/') + '/'
            if any(prefix and current_prefix.startswith(prefix) for prefix in (output_prefix, *managed_prefixes)):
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
