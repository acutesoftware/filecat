"""Shared catalogue queries, provider routing, and desktop command operations."""
import json
import time
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from jsonschema import Draft202012Validator
from PIL import Image

from .backends import execute, llm_settings, validate_ollama_url
from .catalog import connect, encode, now, path_key, resolve_tag, tag_key, transaction
from .images import image_sizes


SORT = {'path': 'f.path', 'file_type': 'f.file_type', 'modified_at': 'f.modified_at',
        'size_bytes': 'f.size_bytes', 'llm_tags_done': 'f.llm_tags_done'}
STATES = {
    'current': "f.is_present AND f.llm_tags_done='Y' AND NOT EXISTS(SELECT 1 FROM pending_classifier p WHERE p.file_id=f.file_id)",
    'pending initial tags': "f.is_present AND f.llm_tags_done='N'",
    'partly classified': "f.is_present AND f.llm_tags_done='Y' AND EXISTS(SELECT 1 FROM pending_classifier p WHERE p.file_id=f.file_id)",
    'missing': 'NOT f.is_present',
    'review required': 'EXISTS(SELECT 1 FROM current_issue i WHERE i.file_id=f.file_id)',
}
FILTER_TYPES = {'text': str, 'group': int, 'file_type': str, 'all_tags': list, 'any_tags': list,
                'exclude_tags': list, 'state': str, 'provider': str, 'model': str,
                'modified_min': int, 'modified_max': int, 'present': bool}


def validate_filters(filters):
    if not isinstance(filters, dict):
        raise ValueError('Filters must be an object')
    for key, value in filters.items():
        if type(value) is not FILTER_TYPES.get(key):
            raise ValueError(f'Invalid filter: {key}')
        if isinstance(value, list):
            for name in value:
                if not isinstance(name, str):
                    raise ValueError('Tag filters must contain names')
                tag_key(name)
    if filters.get('state') and filters['state'] not in STATES:
        raise ValueError('Unknown classification state')
    if filters.get('modified_min', 0) > filters.get('modified_max', 2**63-1):
        raise ValueError('Modified date bounds are reversed')
    return filters


def browse(db, filters, sort='path', descending=False, offset=0, limit=200):
    validate_filters(filters)
    if sort not in SORT:
        raise ValueError('Unsupported sort column')
    where, args = ['1'], []
    state = filters.get('state')
    if filters.get('present', True) and state != 'missing':
        where.append('f.is_present')
    if state:
        where.append(STATES[state])
    for key, clause in (
        ('group', '''EXISTS(SELECT 1 FROM folder_group_path g WHERE g.group_id=?
            AND substr(f.path,1,length(g.root_path))=g.root_path
            AND (g.recursive OR instr(substr(f.path,length(g.root_path)+1),'/')=0))'''),
        ('file_type', 'f.file_type=?'), ('modified_min', 'f.modified_at>=?'),
        ('modified_max', 'f.modified_at<=?'),
    ):
        if key in filters and filters[key] != '':
            where.append(clause)
            args.append(filters[key])
    output = 'SELECT 1 FROM current_classifier_output o WHERE o.file_id=f.file_id'
    backend, model = filters.get('provider'), filters.get('model')
    if backend or model:
        where.append(f'EXISTS({output} AND (? IS NULL OR o.backend=?) AND (? IS NULL OR o.model=?))')
        args.extend([backend, backend, model, model])
    tags = 'SELECT 1 FROM effective_file_tag e JOIN tag t USING(tag_id) WHERE e.file_id=f.file_id'
    if filters.get('text'):
        where.append(f'''(instr(lower(f.path), ?) OR EXISTS({tags} AND
            (instr(lower(t.display_name), ?) OR instr(t.tag_key, ?)))
            OR EXISTS({output} AND (instr(lower(json_extract(o.output_json,'$.description')), ?)
            OR instr(lower(json_extract(o.output_json,'$.summary')), ?))))''')
        args.extend([filters['text'].lower()] * 5)
    for key, template in (
        ('all_tags', 'NOT EXISTS(SELECT 1 FROM json_each(?) j WHERE NOT EXISTS({tags} AND e.tag_id=j.value))'),
        ('any_tags', 'EXISTS({tags} AND e.tag_id IN (SELECT value FROM json_each(?)))'),
        ('exclude_tags', 'NOT EXISTS({tags} AND e.tag_id IN (SELECT value FROM json_each(?)))'),
    ):
        if filters.get(key):
            where.append(template.format(tags=tags))
            args.append(encode([resolve_tag(db, name) for name in filters[key]]))
    direction = 'DESC' if descending else 'ASC'
    return [dict(row) for row in db.execute(f'''SELECT f.file_id,f.path,f.file_type,f.size_bytes,
        f.modified_at,f.llm_tags_done,f.file_revision,f.is_present,
        (SELECT group_concat(t.display_name, ', ') FROM effective_file_tag e JOIN tag t USING(tag_id)
         WHERE e.file_id=f.file_id) AS tags
        FROM file f WHERE {' AND '.join(where)} ORDER BY {SORT[sort]} {direction}, f.file_id
        LIMIT ? OFFSET ?''', (*args, limit, offset))]


def save_search(db, name, filters, mode):
    if not name.strip() or mode not in ('table', 'thumbnails'):
        raise ValueError('A name and valid view mode are required')
    with db:
        db.execute('''INSERT INTO saved_search(name,filters_json,view_mode,created_at,updated_at)
            VALUES (?,?,?,?,?) ON CONFLICT(name) DO UPDATE SET filters_json=excluded.filters_json,
            view_mode=excluded.view_mode,updated_at=excluded.updated_at''',
                   (name.strip(), encode(validate_filters(filters)), mode, now(), now()))


def settings(db):
    return {key: json.loads(value) for key, value in db.execute('SELECT * FROM setting')}


def write_settings(db, values):
    with db:
        db.executemany('INSERT OR REPLACE INTO setting VALUES (?,?)',
                       ((key, encode(value)) for key, value in values.items()))


def effective_config(db, config):
    return {**config, **settings(db).get('image_sizes', {})}


def provider_settings(config, name, profile):
    if set(profile) - {'backend', 'model', 'vision', 'num_ctx', 'ollama_url', 'codex_exe_path'}:
        raise ValueError('Unknown provider field')
    if profile.get('ollama_url'):
        validate_ollama_url(profile['ollama_url'])
    llm = llm_settings({
        **config, 'CODEX_EXE_PATH': profile.get('codex_exe_path', config.get('CODEX_EXE_PATH')),
        'llm': {'profiles': {name: profile}, 'ollama_url': profile.get(
            'ollama_url', config.get('llm', {}).get('ollama_url', 'http://127.0.0.1:11434'))},
    }, name)
    if llm.backend == 'ollama':
        validate_ollama_url(llm.ollama_url)
    if llm.codex_exe_path and not Path(llm.codex_exe_path).is_absolute():
        raise ValueError('Codex executable must be an absolute path')
    return llm


def seed_providers(db, config):
    profiles = config.get('llm', {}).get('profiles', {'qwen3.5:9b': {'backend': 'ollama', 'model': 'qwen3.5:9b'}})
    with db:
        for name, profile in profiles.items():
            db.execute('INSERT OR IGNORE INTO llm_provider(name,profile_json) VALUES (?,?)', (name, encode(profile)))


class Blocked(ValueError):
    pass


class Router:
    def __init__(self, db, config, default, override=None, local_only=False, model=None):
        self.providers = {}
        for row in db.execute('SELECT * FROM llm_provider'):
            self.providers[row['provider_id']] = (row['name'], json.loads(row['profile_json']))
        self.config = config
        self.default = default
        self.override = override
        self.local_only = local_only
        self.model = model
        self.roots = db.execute('''SELECT p.*,
            (coalesce(r.local_only,0) OR coalesce(gr.local_only,0)) AS local_only,
            coalesce(r.provider_id,gr.provider_id) AS provider_id
            FROM folder_group_path p JOIN folder_group g USING(group_id)
            LEFT JOIN folder_route r USING(group_id,root_path)
            LEFT JOIN folder_group_route gr USING(group_id) WHERE g.enabled''').fetchall()

    def __call__(self, job):
        if job['method'] != 'llm':
            return None, None
        matches = [r for r in self.roots if job['path'].startswith(r['root_path'])
                   and (r['recursive'] or '/' not in job['path'][len(r['root_path']):])]
        local = self.local_only or any(r['local_only'] for r in matches)
        overrides = [r for r in matches if r['provider_id'] is not None]
        longest = max((len(r['root_path']) for r in overrides), default=0)
        explicit = {r['provider_id'] for r in overrides if len(r['root_path']) == longest}
        if len(explicit) > 1 and self.override is None:
            raise Blocked('Conflicting equally specific provider overrides')
        selected = self.override or next(iter(explicit), None) or self.default
        fallback = self.override is None and not explicit and local
        candidates = [selected]
        if fallback:
            candidates += [pid for pid in self.providers if pid != selected]
        for pid in candidates:
            if pid not in self.providers:
                continue
            name, profile = self.providers[pid]
            try:
                llm = provider_settings(self.config, name, profile)
            except ValueError:
                continue
            if local and llm.backend != 'ollama':
                continue
            if job['file_type'] == 'image' and not llm.vision:
                continue
            if self.model and pid == self.override:
                from dataclasses import replace
                llm = replace(llm, model=self.model)
            return pid, llm
        raise Blocked('No allowed provider with the required capability')


def router(db, config, override=None, local_only=False, model=None):
    default = settings(db).get('default_provider')
    if default is None:
        name = config.get('llm', {}).get('default', 'qwen3.5:9b')
        row = db.execute('SELECT provider_id FROM llm_provider WHERE name=?', (name,)).fetchone()
        default = row[0] if row else None
    return Router(db, config, default, override, local_only, model)


def merge_tags(db, source, target):
    if source == target:
        raise ValueError('Choose two different tags')
    with transaction(db):
        row = db.execute('SELECT tag_key FROM tag WHERE tag_id=?', (source,)).fetchone()
        if not row or not db.execute('SELECT 1 FROM tag WHERE tag_id=?', (target,)).fetchone():
            raise ValueError('Unknown tag')
        db.execute('''INSERT INTO file_tag SELECT file_id,?,source,state FROM file_tag WHERE tag_id=?
            ON CONFLICT(file_id,tag_id,source) DO UPDATE SET state=
            CASE WHEN excluded.state='excluded' THEN 'excluded' ELSE file_tag.state END''', (target, source))
        db.execute('''INSERT OR IGNORE INTO classifier_required_tag
                      SELECT classifier_id,? FROM classifier_required_tag WHERE tag_id=?''', (target, source))
        db.execute('UPDATE tag_alias SET tag_id=? WHERE tag_id=?', (target, source))
        db.execute('DELETE FROM file_tag WHERE tag_id=?', (source,))
        db.execute('DELETE FROM classifier_required_tag WHERE tag_id=?', (source,))
        db.execute('DELETE FROM tag WHERE tag_id=?', (source,))
        db.execute('INSERT INTO tag_alias VALUES (?,?) ON CONFLICT(alias_key) DO UPDATE SET tag_id=excluded.tag_id',
                   (row[0], target))


def probe(config, name, profile, image, folder, check_time):
    llm = provider_settings(config, name, profile)
    if image and not llm.vision:
        raise ValueError('Provider does not support images')
    schema = {'type': 'object', 'properties': {'color': {'const': 'blue'}},
              'required': ['color'], 'additionalProperties': False}
    with TemporaryDirectory(dir=folder) as temp:
        path = Path(temp) / ('sample.png' if image else 'sample.txt')
        if image:
            with Image.new('RGB', (48, 48), 'blue') as sample:
                sample.save(path)
        else:
            path.write_text('The square is blue.', encoding='utf-8')
        job = {'path': str(path), 'file_type': 'image' if image else 'txt', 'method': 'llm',
               'size_bytes': path.stat().st_size, 'prompt_or_handler': 'Return the color of the square.',
               'output_schema_json': encode(schema), 'check_time': check_time}
        start = time.monotonic()
        result = execute(job, 60, output_dir=folder, llm=llm)
        Draft202012Validator(schema).validate(result.value)
        return f'{result.model or result.backend} in {time.monotonic()-start:.1f} seconds'

