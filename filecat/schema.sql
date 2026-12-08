CREATE TABLE IF NOT EXISTS catalog_configuration (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1)
);

CREATE TABLE IF NOT EXISTS file (
    file_id INTEGER PRIMARY KEY,
    path TEXT NOT NULL UNIQUE,
    file_type TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    modified_at INTEGER NOT NULL,
    file_revision INTEGER NOT NULL DEFAULT 1,
    llm_tags_done TEXT NOT NULL DEFAULT 'N' CHECK (llm_tags_done IN ('N', 'Y')),
    last_seen_at TEXT NOT NULL,
    is_present INTEGER NOT NULL DEFAULT 1 CHECK (is_present IN (0, 1)),
    thumbnail BLOB,
    thumbnail_width INTEGER CHECK (thumbnail_width IS NULL OR thumbnail_width > 0),
    thumbnail_height INTEGER CHECK (thumbnail_height IS NULL OR thumbnail_height > 0),
    thumbnail_revision INTEGER
);
CREATE TABLE IF NOT EXISTS folder_group (
    group_id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    sort_order INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS folder_group_path (
    group_id INTEGER NOT NULL REFERENCES folder_group,
    root_path TEXT NOT NULL,
    recursive INTEGER NOT NULL CHECK (recursive IN (0, 1)),
    PRIMARY KEY (group_id, root_path)
);
CREATE TABLE IF NOT EXISTS tag (
    tag_id INTEGER PRIMARY KEY,
    tag_key TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tag_alias (
    alias_key TEXT PRIMARY KEY NOT NULL,
    tag_id INTEGER NOT NULL REFERENCES tag
);
CREATE TABLE IF NOT EXISTS file_tag (
    file_id INTEGER NOT NULL REFERENCES file,
    tag_id INTEGER NOT NULL REFERENCES tag,
    source TEXT NOT NULL CHECK (source IN ('llm', 'manual')),
    state TEXT NOT NULL CHECK (state IN ('present', 'excluded')),
    PRIMARY KEY (file_id, tag_id, source)
);
CREATE TABLE IF NOT EXISTS classifier (
    classifier_id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    method TEXT NOT NULL CHECK (method IN ('llm', 'python', 'rule')),
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    current_version_id INTEGER,
    FOREIGN KEY (classifier_id, current_version_id)
        REFERENCES classifier_version (classifier_id, classifier_version_id)
);
CREATE TABLE IF NOT EXISTS classifier_version (
    classifier_version_id INTEGER PRIMARY KEY,
    classifier_id INTEGER NOT NULL REFERENCES classifier,
    version_no INTEGER NOT NULL,
    prompt_or_handler TEXT NOT NULL,
    output_schema_json TEXT NOT NULL CHECK (json_valid(output_schema_json)),
    UNIQUE (classifier_id, version_no),
    UNIQUE (classifier_id, classifier_version_id)
);
CREATE TABLE IF NOT EXISTS file_type_classifier (
    file_type TEXT NOT NULL,
    classifier_id INTEGER NOT NULL REFERENCES classifier,
    is_initial_tagger INTEGER NOT NULL CHECK (is_initial_tagger IN (0, 1)),
    PRIMARY KEY (file_type, classifier_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS one_initial_tagger
    ON file_type_classifier (file_type) WHERE is_initial_tagger = 1;
CREATE TABLE IF NOT EXISTS classifier_required_tag (
    classifier_id INTEGER NOT NULL REFERENCES classifier,
    tag_id INTEGER NOT NULL REFERENCES tag,
    PRIMARY KEY (classifier_id, tag_id)
);
CREATE TABLE IF NOT EXISTS classification_run (
    run_id INTEGER PRIMARY KEY,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    stop_reason TEXT,
    outputs_saved INTEGER NOT NULL DEFAULT 0,
    failures INTEGER NOT NULL DEFAULT 0,
    reported_tokens INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS file_classifier_output (
    file_id INTEGER NOT NULL REFERENCES file,
    classifier_id INTEGER NOT NULL REFERENCES classifier,
    file_revision INTEGER NOT NULL,
    classifier_version_id INTEGER NOT NULL,
    output_json TEXT NOT NULL CHECK (json_valid(output_json)),
    completed_at TEXT NOT NULL,
    backend TEXT NOT NULL,
    model TEXT,
    run_id INTEGER REFERENCES classification_run,
    PRIMARY KEY (file_id, classifier_id),
    FOREIGN KEY (classifier_id, classifier_version_id)
        REFERENCES classifier_version (classifier_id, classifier_version_id)
);
CREATE INDEX IF NOT EXISTS file_type_lookup ON file (file_type, is_present, file_id);
CREATE INDEX IF NOT EXISTS file_tag_lookup ON file_tag (tag_id, file_id);

CREATE VIEW IF NOT EXISTS effective_file_tag AS
SELECT ft.file_id, ft.tag_id FROM file_tag ft JOIN file f USING (file_id)
WHERE f.is_present = 1 AND ft.state = 'present'
  AND (ft.source = 'manual' OR (f.llm_tags_done = 'Y' AND NOT EXISTS (
      SELECT 1 FROM file_tag manual WHERE manual.file_id = ft.file_id
        AND manual.tag_id = ft.tag_id AND manual.source = 'manual'
  )));

CREATE VIEW IF NOT EXISTS eligible_classifier AS
SELECT f.file_id, f.path, f.file_type, f.file_revision, f.llm_tags_done,
       f.size_bytes, f.modified_at, c.classifier_id, c.name, c.method,
       c.current_version_id, m.is_initial_tagger
FROM file f JOIN file_type_classifier m ON m.file_type IN (f.file_type, '*')
JOIN classifier c USING (classifier_id)
WHERE f.is_present = 1 AND c.enabled = 1 AND c.current_version_id IS NOT NULL
  AND (m.file_type != '*' OR NOT EXISTS (
      SELECT 1 FROM file_type_classifier exact JOIN classifier ce USING (classifier_id)
      WHERE exact.file_type = f.file_type AND ce.enabled = 1
        AND (exact.classifier_id = m.classifier_id OR (exact.is_initial_tagger = 1 AND m.is_initial_tagger = 1))
  ))
  AND NOT EXISTS (
      SELECT 1 FROM classifier_required_tag req WHERE req.classifier_id = c.classifier_id
        AND NOT EXISTS (SELECT 1 FROM effective_file_tag t
                        WHERE t.file_id = f.file_id AND t.tag_id = req.tag_id)
  )
  AND (c.name != 'gettext' OR (f.file_type = 'image' AND EXISTS (
      SELECT 1 FROM classifier detector
      JOIN file_type_classifier types ON types.classifier_id = detector.classifier_id
      JOIN file_classifier_output result ON result.classifier_id = detector.classifier_id
      WHERE detector.name = 'HAS_TEXT' AND detector.enabled = 1
        AND types.file_type IN (f.file_type, '*')
        AND result.file_id = f.file_id AND result.file_revision = f.file_revision
        AND result.classifier_version_id = detector.current_version_id
        AND json_extract(result.output_json, '$.HAS_TEXT') = 'Y'
  ))
  );

CREATE VIEW IF NOT EXISTS u_file_tags AS
SELECT
    -- Paths use forward slashes. Trim all trailing characters except the last slash.
    substr(f.path, length(rtrim(f.path, replace(f.path, '/', ''))) + 1) AS filename,
    f.llm_tags_done,
    f.path,
    CASE WHEN f.thumbnail_revision = f.file_revision THEN f.thumbnail END AS thumbnail,
    (SELECT json_group_array(tag_key) FROM (
        SELECT t.tag_key
        FROM effective_file_tag e JOIN tag t USING (tag_id)
        WHERE e.file_id = f.file_id
        ORDER BY t.tag_key
    )) AS tags
FROM file f
WHERE f.is_present = 1;

CREATE VIEW IF NOT EXISTS pending_classifier AS
SELECT e.* FROM eligible_classifier e
LEFT JOIN file_classifier_output o USING (file_id, classifier_id)
WHERE (e.is_initial_tagger = 1 AND e.llm_tags_done = 'N')
   OR (e.is_initial_tagger = 0 AND (o.file_id IS NULL OR o.file_revision != e.file_revision
       OR o.classifier_version_id != e.current_version_id));

CREATE VIEW IF NOT EXISTS current_classifier_output AS
SELECT o.*, e.name AS classifier_name
FROM file_classifier_output o JOIN eligible_classifier e USING (file_id, classifier_id)
WHERE o.file_revision = e.file_revision AND o.classifier_version_id = e.current_version_id
  AND (e.is_initial_tagger = 0 OR e.llm_tags_done = 'Y');

CREATE VIEW IF NOT EXISTS u_image_thumbnails AS
SELECT f.file_id, f.path, f.thumbnail_width AS width, f.thumbnail_height AS height,
       'image/png' AS mime_type, f.thumbnail,
       json_extract(o.output_json, '$.HAS_TEXT') AS has_text
FROM file f
LEFT JOIN current_classifier_output o ON o.file_id = f.file_id AND o.classifier_name = 'HAS_TEXT'
WHERE f.is_present = 1 AND f.file_type = 'image' AND f.thumbnail IS NOT NULL
  AND f.thumbnail_revision = f.file_revision;

CREATE VIEW IF NOT EXISTS file_group AS
SELECT DISTINCT f.file_id, p.group_id
FROM file f JOIN folder_group_path p
  ON substr(f.path, 1, length(p.root_path)) = p.root_path
 AND (p.recursive = 1 OR instr(substr(f.path, length(p.root_path) + 1), '/') = 0)
WHERE f.is_present = 1;
