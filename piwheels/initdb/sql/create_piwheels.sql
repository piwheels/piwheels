REVOKE ALL PRIVILEGES ON DATABASE {dbname} FROM PUBLIC;
REVOKE ALL PRIVILEGES ON SCHEMA public FROM PUBLIC;
GRANT CONNECT, TEMP ON DATABASE {dbname} TO {username};
GRANT USAGE ON SCHEMA public TO {username};

-- configuration
-------------------------------------------------------------------------------
-- This table contains a single row persisting configuration information. The
-- id column is redundant other than providing a key. The version column
-- contains a string indicating which version of the software the structure of
-- the database is designed for. Finally, pypi_serial contains the last serial
-- number the master retrieved from PyPI.
-------------------------------------------------------------------------------

CREATE TABLE configuration (
    id INTEGER DEFAULT 1 NOT NULL,
    version VARCHAR(16) DEFAULT '0.6' NOT NULL,
    pypi_serial BIGINT DEFAULT 0 NOT NULL,

    CONSTRAINT config_pk PRIMARY KEY (id)
);

INSERT INTO configuration(id, version) VALUES (1, '0.33');
GRANT SELECT ON configuration TO {username};

-- packages
-------------------------------------------------------------------------------
-- The "packages" table defines all available packages on PyPI, derived from
-- the list_packages() API. The "skip" column defaults to NULL but can be set
-- to a non-empty string indicating why a package should not be built.
-------------------------------------------------------------------------------

CREATE TABLE packages (
    package VARCHAR(200) NOT NULL,
    skip    VARCHAR(100) DEFAULT '' NOT NULL,
    description VARCHAR(200) DEFAULT '' NOT NULL,

    CONSTRAINT packages_pk PRIMARY KEY (package)
);

GRANT SELECT ON packages TO {username};

-- package_names
-------------------------------------------------------------------------------
-- The "package_names" table defines all known aliases names for a package (e.g.
-- Pi_Wheels or pi.wheels as well as the canonical pi-wheels). The date each
-- name was last seen is recorded so we can designate the most recently used
-- alias as the "display name" on the project page. Even if it's never used by
-- the maintainer, the canonical name is always stored here too. The canonical
-- name is always used as the directory name in /simple/ and /project/ but
-- symlinks are created using all known aliases.
-------------------------------------------------------------------------------

CREATE TABLE package_names (
    package VARCHAR(200) NOT NULL,
    name    VARCHAR(200) NOT NULL,
    seen    TIMESTAMP DEFAULT '1970-01-01 00:00:00' NOT NULL,

    CONSTRAINT package_names_pk PRIMARY KEY (name),
    CONSTRAINT package_names_package_fk FOREIGN KEY (package)
        REFERENCES packages ON DELETE CASCADE
);

CREATE INDEX package_names_package ON package_names(package, seen DESC);
GRANT SELECT ON package_names TO {username};

-- versions
-------------------------------------------------------------------------------
-- The "versions" table defines all versions of packages *with files* on PyPI;
-- note that versions without released files (a common occurrence) are
-- excluded. Like the "packages" table, the "skip" column can be set to a
-- non-empty string indicating why a version should not be built. If a version
-- was "binary only" until a source distribution was added to it, the
-- "source_added" column records when that was noticed (it's NULL otherwise).
-------------------------------------------------------------------------------

CREATE TABLE versions (
    package  VARCHAR(200) NOT NULL,
    version  VARCHAR(200) NOT NULL,
    released TIMESTAMP DEFAULT '1970-01-01 00:00:00' NOT NULL,
    skip     VARCHAR(100) DEFAULT '' NOT NULL,
    yanked   BOOLEAN DEFAULT false NOT NULL,
    source_added TIMESTAMP DEFAULT NULL,

    CONSTRAINT versions_pk PRIMARY KEY (package, version),
    CONSTRAINT versions_package_fk FOREIGN KEY (package)
        REFERENCES packages ON DELETE CASCADE
);

CREATE INDEX versions_package ON versions(package);
GRANT SELECT ON versions TO {username};

-- build_abis
-------------------------------------------------------------------------------
-- The "build_abis" table defines the set of CPython ABIs that the master
-- should attempt to build. This table must be populated with rows for anything
-- to be built. In addition, there must be at least one slave for each defined
-- ABI. Typical values are "cp34m", "cp35m", etc. Special ABIs like "none" must
-- NOT be included in the table. The "minor" column is the Python 3 minor
-- version of the ABI (e.g. 9 for "cp39", 11 for "cp311"), derived from the tag,
-- so that ABIs can be compared in order (as strings, "cp39" > "cp311"). The
-- "debian" column is the name of the Debian (and Raspberry Pi OS) release
-- providing that Python version, e.g. "Bookworm", for display on the website;
-- ABIs without one aren't listed there.
-------------------------------------------------------------------------------

CREATE TABLE build_abis (
    abi_tag         VARCHAR(100) NOT NULL,
    skip            VARCHAR(100) DEFAULT '' NOT NULL,
    minor           INTEGER GENERATED ALWAYS AS (
                        CAST(SUBSTRING(abi_tag FROM '^cp3([0-9]+)') AS INTEGER)
                    ) STORED,
    debian          VARCHAR(100) DEFAULT NULL,

    CONSTRAINT build_abis_pk PRIMARY KEY (abi_tag),
    CONSTRAINT build_abis_none_ck CHECK (abi_tag <> 'none')
);

GRANT SELECT ON build_abis TO {username};

-- builds
-------------------------------------------------------------------------------
-- The "builds" table tracks all builds attempted by the system, successful or
-- otherwise. As builds of a given version can be attempted multiple times, the
-- table is keyed by a straight-forward auto-incrementing integer. The package
-- and version columns reference the "versions" table.
--
-- The "built_by" column is an integer indicating which build slave attempted
-- the build; note that slave IDs can be re-assigned by a master restart, and
-- slaves that are restarted are assigned new numbers so this is not a reliable
-- method of discovering exactly which slave built something. It is more useful
-- as a means of determining the distribution of builds over time.
--
-- The "built_at" and "duration" columns simply track when the build started
-- and how long it took, "status" specifies whether or not the build succeeded
-- (true for success, false otherwise).
-------------------------------------------------------------------------------

CREATE TABLE builds (
    build_id        SERIAL NOT NULL,
    package         VARCHAR(200) NOT NULL,
    version         VARCHAR(200) NOT NULL,
    built_by        INTEGER NOT NULL,
    built_at        TIMESTAMP NOT NULL DEFAULT (NOW() AT TIME ZONE 'UTC'),
    duration        INTERVAL NOT NULL,
    status          BOOLEAN DEFAULT true NOT NULL,
    abi_tag         VARCHAR(100) NOT NULL,

    CONSTRAINT builds_pk PRIMARY KEY (build_id),
    CONSTRAINT builds_unique UNIQUE (package, version, built_at, built_by),
    CONSTRAINT builds_versions_fk FOREIGN KEY (package, version)
        REFERENCES versions ON DELETE CASCADE,
    CONSTRAINT builds_built_by_ck CHECK (built_by >= 0)
);

CREATE INDEX builds_timestamp ON builds(built_at DESC NULLS LAST);
CREATE INDEX builds_pkgver ON builds(package, version);
CREATE INDEX builds_pkgverid ON builds(build_id, package, version);
CREATE INDEX builds_pkgverabi ON builds(build_id, package, version, abi_tag);
GRANT SELECT ON builds TO {username};

-- files
-------------------------------------------------------------------------------
-- The "files" table tracks each file generated by a build. The "filename"
-- column is the primary key, and "build_id" is a foreign key referencing the
-- "builds" table above. The "filesize" and "filehash" columns contain the size
-- in bytes and SHA256 hash of the contents respectively.
--
-- The various "*_tag" columns are derived from the "filename" column;
-- effectively these are redundant but are split out as the information is
-- required for things like the build-queue, and indexing of (some of) them is
-- needed for performance.
--
-- The "deleted_at" column is NULL for files that still exist on disk. It is
-- set to the timestamp at which the underlying file was removed (e.g. to
-- reclaim space for old, never-downloaded files) while the row itself is
-- kept, preserving build/file metadata and (crucially) still satisfying the
-- "builds_pending" view's coverage checks so the version isn't re-queued for
-- building just because its file was cleaned up.
-------------------------------------------------------------------------------

CREATE TABLE files (
    filename            VARCHAR(255) NOT NULL,
    build_id            INTEGER NOT NULL,
    filesize            INTEGER NOT NULL,
    filehash            CHAR(64) NOT NULL,
    package_tag         VARCHAR(200) NOT NULL,
    package_version_tag VARCHAR(200) NOT NULL,
    py_version_tag      VARCHAR(100) NOT NULL,
    abi_tag             VARCHAR(100) NOT NULL,
    platform_tag        VARCHAR(100) NOT NULL,
    requires_python     VARCHAR(200) NULL,
    location            VARCHAR(100) NOT NULL DEFAULT '/simple',
    deleted_at          TIMESTAMP DEFAULT NULL,

    CONSTRAINT files_pk PRIMARY KEY (filename),
    CONSTRAINT files_builds_fk FOREIGN KEY (build_id)
        REFERENCES builds (build_id) ON DELETE CASCADE
);

CREATE INDEX files_builds ON files(build_id);
CREATE INDEX files_size ON files(platform_tag, filesize) WHERE platform_tag <> 'linux_armv6l';
CREATE INDEX files_abi ON files(build_id, abi_tag);
CREATE INDEX files_packages ON files(package_tag);
GRANT SELECT ON files TO {username};

-- dependencies
-------------------------------------------------------------------------------
-- The "dependencies" table tracks the libraries that need to be installed for
-- a given wheel to operate correctly. The primary key is a combination of the
-- "filename" that the dependency applies to, and the name of the "dependency"
-- that needs installing. One additional column records the "tool" that the
-- dependency needs installing with (at the moment this will always be apt but
-- it's possible in future that pip will be included here).
-------------------------------------------------------------------------------

CREATE TABLE dependencies (
    filename            VARCHAR(255) NOT NULL,
    tool                VARCHAR(10) DEFAULT 'apt' NOT NULL,
    dependency          VARCHAR(255) NOT NULL,

    CONSTRAINT dependencies_pk PRIMARY KEY (filename, tool, dependency),
    CONSTRAINT dependencies_files_fk FOREIGN KEY (filename)
        REFERENCES files(filename) ON DELETE CASCADE,
    CONSTRAINT dependencies_tool_ck CHECK (tool IN ('apt', 'pip', ''))
);

GRANT SELECT ON dependencies TO {username};

-- downloads
-------------------------------------------------------------------------------
-- The "downloads" table tracks the files that are downloaded by piwheels
-- users.
-------------------------------------------------------------------------------

CREATE TABLE downloads (
    filename            VARCHAR(255) NOT NULL,
    accessed_by         INET NOT NULL,
    accessed_at         TIMESTAMP NOT NULL,
    arch                VARCHAR(100) DEFAULT NULL,
    distro_name         VARCHAR(100) DEFAULT NULL,
    distro_version      VARCHAR(100) DEFAULT NULL,
    os_name             VARCHAR(100) DEFAULT NULL,
    os_version          VARCHAR(100) DEFAULT NULL,
    py_name             VARCHAR(100) DEFAULT NULL,
    py_version          VARCHAR(100) DEFAULT NULL,
    installer_name      VARCHAR(20) DEFAULT NULL,
    installer_version   VARCHAR(100) DEFAULT NULL,
    setuptools_version  VARCHAR(100) DEFAULT NULL
);

CREATE INDEX downloads_files ON downloads(filename);
CREATE INDEX downloads_accessed_at ON downloads(accessed_at DESC);
GRANT SELECT ON downloads TO {username};

-- downloads_by_month
-------------------------------------------------------------------------------
-- The "downloads_by_month" table holds the total number of rows in
-- "downloads" for each complete month (month is the first day of the
-- month, in UTC). It's maintained by get_initial_statistics() so that the
-- all-time download count doesn't require counting the entire downloads
-- table.
-------------------------------------------------------------------------------

CREATE TABLE downloads_by_month (
    month   DATE NOT NULL,
    total   BIGINT NOT NULL,

    CONSTRAINT downloads_by_month_pk PRIMARY KEY (month)
);

GRANT SELECT ON downloads_by_month TO {username};

-- metadata_downloads
-------------------------------------------------------------------------------
-- The "metadata_downloads" table tracks requests for .whl.metadata files,
-- which pip fetches (PEP 658) before deciding whether to download the wheel.
-------------------------------------------------------------------------------

CREATE TABLE metadata_downloads (
    filename            VARCHAR(255) NOT NULL,
    accessed_by         INET NOT NULL,
    accessed_at         TIMESTAMP NOT NULL,
    arch                VARCHAR(100) DEFAULT NULL,
    distro_name         VARCHAR(100) DEFAULT NULL,
    distro_version      VARCHAR(100) DEFAULT NULL,
    os_name             VARCHAR(100) DEFAULT NULL,
    os_version          VARCHAR(100) DEFAULT NULL,
    py_name             VARCHAR(100) DEFAULT NULL,
    py_version          VARCHAR(100) DEFAULT NULL,
    installer_name      VARCHAR(20) DEFAULT NULL,
    installer_version   VARCHAR(100) DEFAULT NULL,
    setuptools_version  VARCHAR(100) DEFAULT NULL
);

CREATE INDEX metadata_downloads_files ON metadata_downloads(filename);
CREATE INDEX metadata_downloads_accessed_at ON metadata_downloads(accessed_at DESC);
GRANT SELECT ON metadata_downloads TO {username};

-- project_page_hits
-------------------------------------------------------------------------------
-- The "project_page_hits" table tracks the views of project pages by users.
-------------------------------------------------------------------------------

CREATE TABLE project_page_hits (
    package             VARCHAR(200) NOT NULL,
    accessed_by         INET NOT NULL,
    accessed_at         TIMESTAMP NOT NULL,
    user_agent          VARCHAR(2000),
    bot                 BOOLEAN DEFAULT false NOT NULL
);

CREATE INDEX project_page_hits_package ON project_page_hits(package);
CREATE INDEX project_page_hits_accessed_at ON project_page_hits(accessed_at DESC);
GRANT SELECT ON project_page_hits TO {username};

-- project_json_downloads
-------------------------------------------------------------------------------
-- The "project_json_downloads" table tracks the downloads of project JSON by
-- users.
-------------------------------------------------------------------------------

CREATE TABLE project_json_downloads (
    package             VARCHAR(200) NOT NULL,
    accessed_by         INET NOT NULL,
    accessed_at         TIMESTAMP NOT NULL,
    user_agent          VARCHAR(2000)
);

CREATE INDEX project_json_downloads_package ON project_json_downloads(package);
CREATE INDEX project_json_downloads_accessed_at ON project_json_downloads(accessed_at DESC);
GRANT SELECT ON project_json_downloads TO {username};

-- web_page_hits
-------------------------------------------------------------------------------
-- The "web_page_hits" table tracks the views of static web pages by users.
-------------------------------------------------------------------------------

CREATE TABLE web_page_hits (
    page                VARCHAR(30) NOT NULL,
    accessed_by         INET NOT NULL,
    accessed_at         TIMESTAMP NOT NULL,
    user_agent          VARCHAR(2000),
    bot                 BOOLEAN DEFAULT false NOT NULL
);

CREATE INDEX web_page_hits_package ON web_page_hits(page);
CREATE INDEX web_page_hits_accessed_at ON web_page_hits(accessed_at DESC);
GRANT SELECT ON web_page_hits TO {username};

-- rewrites_pending
-------------------------------------------------------------------------------
-- The "rewrites_pending" table stores the state of the_secretary's queue
-- between runs of the master. Under ordinary circumstances the table is empty,
-- but when the master terminates, the task stores the state of its internal
-- buffer in this table, restoring it (and emptying the table) on restart.
-------------------------------------------------------------------------------

CREATE TABLE rewrites_pending (
    package        VARCHAR(200) NOT NULL,
    added_at       TIMESTAMP NOT NULL,
    command        VARCHAR(8) NOT NULL,

    CONSTRAINT rewrites_pending_pk PRIMARY KEY (package),
    CONSTRAINT rewrites_pending_command_ck CHECK
        (command IN ('PROJECT', 'BOTH'))
);

CREATE INDEX rewrites_pending_added ON rewrites_pending(added_at);
GRANT SELECT ON rewrites_pending TO {username};

-- preinstalled_apt_packages
-------------------------------------------------------------------------------
-- The "preinstalled_apt_packages" table stores the apt packages which are
-- preinstalled in each distro version (where a distro version maps directly to
-- an ABI) so that the relevant apt packages can be excluded from the
-- dependencies shown for a particular piwheels package. The table should be
-- populated with all the apt packages preinstalled in the "Lite" version of the
-- OS release.
-------------------------------------------------------------------------------

CREATE TABLE preinstalled_apt_packages (
    abi_tag        VARCHAR(100) NOT NULL,
    apt_package    VARCHAR(255) NOT NULL,

    CONSTRAINT preinstalled_apt_packages_pk PRIMARY KEY (abi_tag, apt_package),
    CONSTRAINT preinstalled_apt_packages_abi_tag_fk FOREIGN KEY (abi_tag)
        REFERENCES build_abis (abi_tag) ON DELETE CASCADE
);

CREATE INDEX preinstalled_apt_packages_abi_tag ON preinstalled_apt_packages(abi_tag);
GRANT SELECT ON preinstalled_apt_packages TO {username};

-- builds_pending
-------------------------------------------------------------------------------
-- The "builds_pending" view is the basis of the build queue in the master. The
-- "packages", "versions" and "build_abis" tables form the basis of what needs
-- to be built. The "builds" and "files" tables define what's been attempted,
-- what's succeeded, and for which ABIs. This view combines all this
-- information and returns "package", "version", "abi" tuples defining what
-- requires building next and on which ABI.
--
-- There are some things to note about the behaviour of the queue. When no
-- builds of a package have been attempted, only the "lowest" ABI is attempted.
-- This is because most packages wind up with the "none" ABI which is
-- compatible with everything. The "lowest" is attempted just in case
-- dependencies in later Python versions are incompatible with earlier
-- versions. Once a package has a file with the "none" ABI, no further builds
-- are attempted (naturally). Only if the initial build generated something
-- with a specific ABI (something other than "none"), or if the initial build
-- fails are builds for the other ABIs listed in "build_abis" attempted. Each
-- ABI is attempted in order until a build succeeds in producing an ABI "none"
-- package, or we run out of active ABIs.
-------------------------------------------------------------------------------

CREATE VIEW builds_pending AS
-- Finally, because I can't write this in order due to postgres' annoying
-- materialization of CTEs, the same set as below but augmented with a per-ABI
-- build queue position, based on version release date, primarily for the
-- purposes of filtering
SELECT
    abi_tag,
    ROW_NUMBER() OVER (PARTITION BY abi_tag ORDER BY released) AS position,
    package,
    version
FROM
    (
        -- The set of package versions against each ABI for which they haven't
        -- been attempted and for which no covering "none" ABI wheel exists
        SELECT
            q.package,
            q.version,
            v.released,
            MIN(q.abi_tag) AS abi_tag
        FROM
            (
                -- The set of package versions X build ABIs that we want to
                -- exist once the queue is complete
                SELECT
                    v.package,
                    v.version,
                    b.abi_tag
                FROM
                    packages AS p
                    JOIN versions AS v ON v.package = p.package
                    CROSS JOIN build_abis AS b
                WHERE
                    v.skip = ''
                    AND p.skip = ''
                    AND b.skip = ''

                EXCEPT ALL

                (
                    -- The set of package versions that successfully produced
                    -- wheels with ABI "none", and which therefore count as
                    -- all build ABIs
                    SELECT
                        b.package,
                        b.version,
                        v.abi_tag
                    FROM
                        builds AS b
                        JOIN files AS f ON b.build_id = f.build_id
                        CROSS JOIN build_abis AS v
                    WHERE f.abi_tag = 'none'

                    UNION ALL

                    -- The set of package versions that successfully produced a
                    -- wheel with a single ABI (abi_tag <> 'none') or which
                    -- were attempted but failed (build_id IS NULL)
                    SELECT
                        b.package,
                        b.version,
                        COALESCE(f.abi_tag, b.abi_tag) AS abi_tag
                    FROM
                        builds AS b
                        LEFT JOIN files AS f ON b.build_id = f.build_id
                    WHERE
                        f.build_id IS NULL
                        OR f.abi_tag <> 'none'
                )
            ) AS q
            JOIN versions v ON q.package = v.package AND q.version = v.version
        GROUP BY
            q.package,
            q.version,
            v.released
    ) AS t;

GRANT SELECT ON builds_pending TO {username};

-- get_pypi_serial()
-------------------------------------------------------------------------------
-- Retrieves the current PyPI serial number from the "configuration" table.
-------------------------------------------------------------------------------

CREATE FUNCTION get_pypi_serial()
    RETURNS BIGINT
    LANGUAGE SQL
    RETURNS NULL ON NULL INPUT
    SECURITY DEFINER
    SET search_path = public, pg_temp
AS $sql$
    SELECT pypi_serial FROM configuration WHERE id = 1;
$sql$;

REVOKE ALL ON FUNCTION get_pypi_serial() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION get_pypi_serial() TO {username};

-- set_pypi_serial(new_serial)
-------------------------------------------------------------------------------
-- Called to update the last PyPI serial number seen in the "configuration"
-- table.
-------------------------------------------------------------------------------

CREATE FUNCTION set_pypi_serial(new_serial INTEGER)
    RETURNS VOID
    LANGUAGE plpgsql
    CALLED ON NULL INPUT
    SECURITY DEFINER
    SET search_path = public, pg_temp
AS $sql$
BEGIN
    IF (SELECT pypi_serial FROM configuration) > new_serial THEN
        RAISE EXCEPTION integrity_constraint_violation
            USING MESSAGE = 'pypi_serial number cannot go backwards';
    END IF;
    UPDATE configuration SET pypi_serial = new_serial WHERE id = 1;
END;
$sql$;

REVOKE ALL ON FUNCTION set_pypi_serial(INTEGER) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION set_pypi_serial(INTEGER) TO {username};

-- add_new_package(package, skip='', description='')
-------------------------------------------------------------------------------
-- Called to insert a new row in the "packages" table.
-------------------------------------------------------------------------------

CREATE FUNCTION add_new_package(package TEXT, skip TEXT = '', description TEXT = '')
    RETURNS BOOLEAN
    LANGUAGE plpgsql
    CALLED ON NULL INPUT
    SECURITY DEFINER
    SET search_path = public, pg_temp
AS $sql$
BEGIN
    INSERT INTO packages (package, skip, description)
        VALUES (package, skip, description);
    RETURN true;
EXCEPTION
    WHEN unique_violation THEN RETURN false;
END;
$sql$;

REVOKE ALL ON FUNCTION add_new_package(TEXT, TEXT, TEXT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION add_new_package(TEXT, TEXT, TEXT) TO {username};

-- add_new_package_version(package, version, released=NULL, skip=NULL)
-------------------------------------------------------------------------------
-- Called to insert a new row in the "versions" table.
-------------------------------------------------------------------------------

CREATE FUNCTION add_new_package_version(
    package TEXT,
    version TEXT,
    released TIMESTAMP = NULL,
    skip TEXT = ''
)
    RETURNS BOOLEAN
    LANGUAGE plpgsql
    CALLED ON NULL INPUT
    SECURITY DEFINER
    SET search_path = public, pg_temp
AS $sql$
BEGIN
    INSERT INTO versions (package, version, released, skip)
        VALUES (package, version, COALESCE(released, '1970-01-01 00:00:00'), skip);
    RETURN true;
EXCEPTION
    WHEN unique_violation THEN RETURN false;
END;
$sql$;

REVOKE ALL ON FUNCTION add_new_package_version(
    TEXT, TEXT, TIMESTAMP, TEXT
    ) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION add_new_package_version(
    TEXT, TEXT, TIMESTAMP, TEXT
    ) TO {username};

-- add_package_name(canon_name, alt_name, last_seen)
-------------------------------------------------------------------------------
-- Called to add a new package alias or update the last seen timestamp.
-------------------------------------------------------------------------------

CREATE FUNCTION add_package_name(
    canon_name TEXT,
    alt_name TEXT,
    last_seen TIMESTAMP
)
    RETURNS VOID
    LANGUAGE SQL
    CALLED ON NULL INPUT
    SECURITY DEFINER
    SET search_path = public, pg_temp
AS $sql$
    INSERT INTO package_names (package, name, seen)
    VALUES (canon_name, alt_name, last_seen)
    ON CONFLICT (name) DO
        UPDATE SET seen = last_seen
$sql$;

REVOKE ALL ON FUNCTION add_package_name(TEXT, TEXT, TIMESTAMP) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION add_package_name(TEXT, TEXT, TIMESTAMP) TO {username};

-- get_project_data(package)
-------------------------------------------------------------------------------
-- Retrieve all data required to build the "project" page for the specified
-- package.
-------------------------------------------------------------------------------

CREATE FUNCTION get_project_data(pkg TEXT)
    RETURNS JSON
    LANGUAGE SQL
    RETURNS NULL ON NULL INPUT
    SECURITY DEFINER
    SET search_path = public, pg_temp
AS $sql$
    WITH abi_scores AS (
        SELECT
            v.version,
            b.build_id,
            CASE
                WHEN ba.abi_tag = b.abi_tag THEN
                CASE
                    -- Best case: builder of requested ABI produced compiled
                    -- file of requested ABI
                    WHEN b.status AND f.abi_tag = ba.abi_tag THEN 5
                    -- Good case: builder of expected ABI produced 'none' ABI
                    -- build
                    WHEN b.status AND f.abi_tag = 'none' THEN 4
                    WHEN b.status AND f.abi_tag = 'abi3' THEN 4
                    -- Builder of requested ABI produced failure
                    WHEN NOT b.status THEN 2
                    -- Builder of requested ABI succeeded but produced no
                    -- files (or files were overwritten by duplicate attempt)
                    WHEN b.status AND f.abi_tag is NULL THEN 1
                    -- Pending build for the requested ABI
                    WHEN b.status IS NULL THEN 0
                    -- Unexpected case
                    ELSE -2
                END
                ELSE
                CASE
                    -- Weird case: builder of different ABI produced compiled
                    -- file with requested ABI
                    WHEN b.status AND f.abi_tag = ba.abi_tag THEN 4
                    -- Good case: builder of unexpected ABI produced compatible
                    -- build. A "none" wheel counts for every ABI, matching
                    -- the build queue (see builds_pending); an "abi3" wheel
                    -- only for the same or later Python versions
                    WHEN b.status AND f.abi_tag = 'none' THEN 3
                    WHEN b.status AND f.abi_tag = 'abi3'
                        AND bb.minor <= ba.minor THEN 3
                    -- Skipped package/version with no build, or pending build
                    WHEN b.status IS NULL THEN 1
                    -- Irrelevant cases
                    WHEN b.status THEN -1
                    WHEN NOT b.status THEN -1
                    -- Unexpected case
                    ELSE -2
                END
            END AS score,
            CASE f.abi_tag
                WHEN 'none' THEN ba.abi_tag
                WHEN 'abi3' THEN ba.abi_tag
                ELSE COALESCE(f.abi_tag, b.abi_tag, ba.abi_tag)
            END AS calc_abi_tag,
            CASE
                -- Check for actual successful files first, so that imported
                -- wheels on skipped versions/packages show as success not skip
                WHEN b.status AND f.build_id IS NOT NULL
                    AND f.deleted_at IS NULL THEN 'success'
                WHEN p.skip <> '' THEN 'skip'
                WHEN v.skip <> '' THEN 'skip'
                -- Build succeeded and produced a file, but the file has since
                -- been removed from disk (e.g. cleaned up for never having
                -- been downloaded); the build itself still "counts" so the
                -- version isn't re-queued
                WHEN b.status AND f.build_id IS NOT NULL THEN 'deleted'
                WHEN NOT b.status THEN 'fail'
                WHEN b.build_id IS NULL THEN 'pending'
                ELSE 'error'
            END AS calc_status
        FROM
            packages p
            JOIN versions v USING (package)
            CROSS JOIN build_abis ba
            -- All builds of the version; the scores above decide which are
            -- relevant to each ABI
            LEFT JOIN builds b
                ON b.package = v.package
                AND b.version = v.version
            LEFT JOIN files f USING (build_id)
            LEFT JOIN build_abis bb ON bb.abi_tag = b.abi_tag
        WHERE ba.skip = ''
        AND v.package = pkg

        UNION ALL

        -- A baseline "no build" row for every version and ABI, so that each
        -- ABI appears in the output even when all of the version's builds
        -- are irrelevant to it (e.g. a failed build for another ABI)
        SELECT
            v.version,
            NULL AS build_id,
            0 AS score,
            ba.abi_tag AS calc_abi_tag,
            CASE
                WHEN p.skip <> '' THEN 'skip'
                WHEN v.skip <> '' THEN 'skip'
                ELSE 'pending'
            END AS calc_status
        FROM
            packages p
            JOIN versions v USING (package)
            CROSS JOIN build_abis ba
        WHERE ba.skip = ''
        AND v.package = pkg
    ),
    abi_parts AS (
        SELECT
            abi_scores.*,
            ROW_NUMBER() OVER (
                PARTITION BY version, calc_abi_tag
                ORDER BY score DESC
            ) AS num
        FROM abi_scores
    ),
    abi_objects AS (
        SELECT
            version,
            json_object_agg(
                calc_abi_tag,
                json_build_object(
                    'status', calc_status,
                    'build_id', build_id
                )
            ) AS obj
        FROM abi_parts
        WHERE score >= 0
        AND num = 1
        GROUP BY version
    ),
    file_objects AS (
        SELECT
            b.version,
            json_object_agg(
                f.filename,
                json_build_object(
                    'location', f.location,
                    'hash', f.filehash,
                    'size', f.filesize,
                    'abi_builder', b.abi_tag,
                    'abi_file', f.abi_tag,
                    'platform', f.platform_tag,
                    'requires_python', f.requires_python,
                    'apt_dependencies', (
                        SELECT
                            COALESCE(json_agg(dependency), '{{}}')
                        FROM (
                            SELECT dependency
                            FROM dependencies
                            WHERE filename = f.filename AND tool = 'apt'
                            EXCEPT ALL
                            SELECT apt_package
                            FROM preinstalled_apt_packages
                            WHERE abi_tag = f.abi_tag
                        ) AS d
                    ),
                    'pip_dependencies', (
                        SELECT
                            COALESCE(json_agg(dependency), '{{}}')
                        FROM (
                            SELECT dependency
                            FROM dependencies
                            WHERE filename = f.filename AND tool = 'pip'
                        ) AS d
                    )
                )
            ) AS obj
        FROM files f
        JOIN builds b USING (build_id)
        WHERE b.package = pkg
        AND f.deleted_at IS NULL
        GROUP BY b.version
    )
    VALUES (
        json_build_object(
            'name', (
                SELECT name
                FROM package_names
                WHERE package = pkg
                ORDER BY seen DESC
                LIMIT 1
            ),
            'description', (
                SELECT description
                FROM packages
                WHERE package = pkg
            ),
            'releases', (
                SELECT COALESCE(json_object_agg(
                    v.version,
                    json_build_object(
                        'yanked', v.yanked,
                        'released', v.released AT TIME ZONE 'UTC',
                        'skip', COALESCE(NULLIF(v.skip, ''), p.skip),
                        'files', COALESCE(f.obj, '{{}}'),
                        'abis', COALESCE(a.obj, '{{}}')
                    )
                ), '{{}}')
                FROM
                    packages p
                    JOIN versions v USING (package)
                    LEFT JOIN file_objects f USING (version)
                    LEFT JOIN abi_objects a USING (version)
                WHERE p.package = pkg
            )
        )
    );
$sql$;

REVOKE ALL ON FUNCTION get_project_data(TEXT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION get_project_data(TEXT) TO {username};

-- get_package_aliases(package)
-------------------------------------------------------------------------------
-- Retrieve all aliases for *package* (not including the canonical name
-- itself).
-------------------------------------------------------------------------------

CREATE FUNCTION get_package_aliases(pkg TEXT)
    RETURNS TABLE(
        name package_names.name%TYPE
    )
    LANGUAGE SQL
    RETURNS NULL ON NULL INPUT
    SECURITY DEFINER
    SET search_path = public, pg_temp
AS $sql$
    SELECT name
    FROM package_names
    WHERE package = pkg
    AND name != pkg
$sql$;

REVOKE ALL ON FUNCTION get_package_aliases(TEXT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION get_package_aliases(TEXT) TO {username};

-- set_package_description(package, description)
-------------------------------------------------------------------------------
-- Called to update the description for *package* in the packages table.
-------------------------------------------------------------------------------

CREATE FUNCTION set_package_description(pkg TEXT, dsc TEXT)
    RETURNS VOID
    LANGUAGE SQL
    CALLED ON NULL INPUT
    SECURITY DEFINER
    SET search_path = public, pg_temp
AS $sql$
    UPDATE packages
    SET description = dsc
    WHERE package = pkg;
$sql$;

REVOKE ALL ON FUNCTION set_package_description(TEXT, TEXT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION set_package_description(TEXT, TEXT) TO {username};

-- skip_package(package, reason)
-------------------------------------------------------------------------------
-- Sets the "skip" field on the specified row in "packages" to the given value.
-------------------------------------------------------------------------------

CREATE FUNCTION skip_package(pkg TEXT, reason TEXT)
    RETURNS VOID
    LANGUAGE SQL
    CALLED ON NULL INPUT
    SECURITY DEFINER
    SET search_path = public, pg_temp
AS $sql$
    UPDATE packages SET skip = reason WHERE package = pkg;
$sql$;

REVOKE ALL ON FUNCTION skip_package(TEXT, TEXT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION skip_package(TEXT, TEXT) TO {username};

-- skip_package_version(package, version, reason)
-------------------------------------------------------------------------------
-- Sets the "skip" field on the specified row in "versions" to the given value.
-- If this enables a "binary only" version, "source_added" is set too, so that
-- get_build_queue can delay building it.
-------------------------------------------------------------------------------

CREATE FUNCTION skip_package_version(pkg TEXT, ver TEXT, reason TEXT)
    RETURNS VOID
    LANGUAGE SQL
    CALLED ON NULL INPUT
    SECURITY DEFINER
    SET search_path = public, pg_temp
AS $sql$
    UPDATE versions SET
        skip = reason,
        source_added = CASE
            WHEN skip = 'binary only' AND reason = ''
                THEN CURRENT_TIMESTAMP AT TIME ZONE 'UTC'
            ELSE source_added
        END
    WHERE package = pkg AND version = ver;
$sql$;

REVOKE ALL ON FUNCTION skip_package_version(TEXT, TEXT, TEXT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION skip_package_version(TEXT, TEXT, TEXT) TO {username};

-- delete_package(package)
-------------------------------------------------------------------------------
-- Deletes the specified package from the packages table.
-------------------------------------------------------------------------------

CREATE FUNCTION delete_package(pkg TEXT)
    RETURNS VOID
    LANGUAGE SQL
    CALLED ON NULL INPUT
    SECURITY DEFINER
    SET search_path = public, pg_temp
AS $sql$
    DELETE FROM packages
    WHERE package = pkg;
$sql$;

REVOKE ALL ON FUNCTION delete_package(TEXT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION delete_package(TEXT) TO {username};

-- delete_version(package, version)
-------------------------------------------------------------------------------
-- Deletes the specified package version from the versions table.
-------------------------------------------------------------------------------

CREATE FUNCTION delete_version(pkg TEXT, ver TEXT)
    RETURNS VOID
    LANGUAGE SQL
    CALLED ON NULL INPUT
    SECURITY DEFINER
    SET search_path = public, pg_temp
AS $sql$
    DELETE FROM versions
    WHERE package = pkg
    AND version = ver;
$sql$;

REVOKE ALL ON FUNCTION delete_version(TEXT, TEXT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION delete_version(TEXT, TEXT) TO {username};

-- yank_version(package, version)
-------------------------------------------------------------------------------
-- Marks the specified version as "yanked".
-------------------------------------------------------------------------------

CREATE FUNCTION yank_version(pkg TEXT, ver TEXT)
    RETURNS VOID
    LANGUAGE SQL
    CALLED ON NULL INPUT
    SECURITY DEFINER
    SET search_path = public, pg_temp
AS $sql$
    UPDATE versions
    SET yanked = true
    WHERE package = pkg
    AND version = ver;
$sql$;

REVOKE ALL ON FUNCTION yank_version(TEXT, TEXT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION yank_version(TEXT, TEXT) TO {username};

-- unyank_version(package, version)
-------------------------------------------------------------------------------
-- Marks the specified version as not "yanked".
-------------------------------------------------------------------------------

CREATE FUNCTION unyank_version(pkg TEXT, ver TEXT)
    RETURNS VOID
    LANGUAGE SQL
    CALLED ON NULL INPUT
    SECURITY DEFINER
    SET search_path = public, pg_temp
AS $sql$
    UPDATE versions
    SET yanked = false
    WHERE package = pkg
    AND version = ver;
$sql$;

REVOKE ALL ON FUNCTION unyank_version(TEXT, TEXT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION unyank_version(TEXT, TEXT) TO {username};

-- log_download(filename, accessed_by, accessed_at, arch, distro_name,
--              distro_version, os_name, os_version, py_name, py_version,
--              installer_name, installer_version, setuptools_version)
-------------------------------------------------------------------------------
-- Adds a new entry to the downloads table.
-------------------------------------------------------------------------------

CREATE FUNCTION log_download(
    filename TEXT,
    accessed_by INET,
    accessed_at TIMESTAMP,
    arch TEXT = NULL,
    distro_name TEXT = NULL,
    distro_version TEXT = NULL,
    os_name TEXT = NULL,
    os_version TEXT = NULL,
    py_name TEXT = NULL,
    py_version TEXT = NULL,
    installer_name TEXT = NULL,
    installer_version TEXT = NULL,
    setuptools_version TEXT = NULL
)
    RETURNS VOID
    LANGUAGE SQL
    CALLED ON NULL INPUT
    SECURITY DEFINER
    SET search_path = public, pg_temp
AS $sql$
    INSERT INTO downloads (
        filename,
        accessed_by,
        accessed_at,
        arch,
        distro_name,
        distro_version,
        os_name,
        os_version,
        py_name,
        py_version,
        installer_name,
        installer_version,
        setuptools_version
    )
    VALUES (
        filename,
        accessed_by,
        accessed_at,
        arch,
        distro_name,
        distro_version,
        os_name,
        os_version,
        py_name,
        py_version,
        installer_name,
        installer_version,
        setuptools_version
    );
$sql$;

REVOKE ALL ON FUNCTION log_download(
    TEXT, INET, TIMESTAMP,
    TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT
    ) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION log_download(
    TEXT, INET, TIMESTAMP,
    TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT
    ) TO {username};

-- log_metadata_download(filename, accessed_by, accessed_at, arch, distro_name,
--                       distro_version, os_name, os_version, py_name,
--                       py_version, installer_name, installer_version,
--                       setuptools_version)
-------------------------------------------------------------------------------
-- Adds a new entry to the metadata_downloads table.
-------------------------------------------------------------------------------

CREATE FUNCTION log_metadata_download(
    filename TEXT,
    accessed_by INET,
    accessed_at TIMESTAMP,
    arch TEXT = NULL,
    distro_name TEXT = NULL,
    distro_version TEXT = NULL,
    os_name TEXT = NULL,
    os_version TEXT = NULL,
    py_name TEXT = NULL,
    py_version TEXT = NULL,
    installer_name TEXT = NULL,
    installer_version TEXT = NULL,
    setuptools_version TEXT = NULL
)
    RETURNS VOID
    LANGUAGE SQL
    CALLED ON NULL INPUT
    SECURITY DEFINER
    SET search_path = public, pg_temp
AS $sql$
    INSERT INTO metadata_downloads (
        filename,
        accessed_by,
        accessed_at,
        arch,
        distro_name,
        distro_version,
        os_name,
        os_version,
        py_name,
        py_version,
        installer_name,
        installer_version,
        setuptools_version
    )
    VALUES (
        filename,
        accessed_by,
        accessed_at,
        arch,
        distro_name,
        distro_version,
        os_name,
        os_version,
        py_name,
        py_version,
        installer_name,
        installer_version,
        setuptools_version
    );
$sql$;

REVOKE ALL ON FUNCTION log_metadata_download(
    TEXT, INET, TIMESTAMP,
    TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT
    ) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION log_metadata_download(
    TEXT, INET, TIMESTAMP,
    TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT
    ) TO {username};

-- log_project(package, accessed_by, accessed_at)
-------------------------------------------------------------------------------
-- Adds a new entry to the project_page_hits table.
-------------------------------------------------------------------------------

CREATE FUNCTION log_project(
    package TEXT,
    accessed_by INET,
    accessed_at TIMESTAMP,
    user_agent TEXT
)
    RETURNS VOID
    LANGUAGE SQL
    CALLED ON NULL INPUT
    SECURITY DEFINER
    SET search_path = public, pg_temp
AS $sql$
    INSERT INTO project_page_hits (
        package,
        accessed_by,
        accessed_at,
        user_agent
    )
    VALUES (
        package,
        accessed_by,
        accessed_at,
        user_agent
    );
$sql$;

REVOKE ALL ON FUNCTION log_project(
    TEXT, INET, TIMESTAMP, TEXT
    ) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION log_project(
    TEXT, INET, TIMESTAMP, TEXT
    ) TO {username};

-- log_json(package, accessed_by, accessed_at, user_agent)
-------------------------------------------------------------------------------
-- Adds a new entry to the project_json_downloads table.
-------------------------------------------------------------------------------

CREATE FUNCTION log_json(
    package TEXT,
    accessed_by INET,
    accessed_at TIMESTAMP,
    user_agent TEXT
)
    RETURNS VOID
    LANGUAGE SQL
    CALLED ON NULL INPUT
    SECURITY DEFINER
    SET search_path = public, pg_temp
AS $sql$
    INSERT INTO project_json_downloads (
        package,
        accessed_by,
        accessed_at,
        user_agent
    )
    VALUES (
        package,
        accessed_by,
        accessed_at,
        user_agent
    );
$sql$;

REVOKE ALL ON FUNCTION log_json(
    TEXT, INET, TIMESTAMP, TEXT
    ) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION log_json(
    TEXT, INET, TIMESTAMP, TEXT
    ) TO {username};

-- log_page(page, accessed_by, accessed_at)
-------------------------------------------------------------------------------
-- Adds a new entry to the web_page_hits table.
-------------------------------------------------------------------------------

CREATE FUNCTION log_page(
    page TEXT,
    accessed_by INET,
    accessed_at TIMESTAMP,
    user_agent TEXT
)
    RETURNS VOID
    LANGUAGE SQL
    CALLED ON NULL INPUT
    SECURITY DEFINER
    SET search_path = public, pg_temp
AS $sql$
    INSERT INTO web_page_hits (
        page,
        accessed_by,
        accessed_at,
        user_agent
    )
    VALUES (
        page,
        accessed_by,
        accessed_at,
        user_agent
    );
$sql$;

REVOKE ALL ON FUNCTION log_page(
    TEXT, INET, TIMESTAMP, TEXT
    ) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION log_page(
    TEXT, INET, TIMESTAMP, TEXT
    ) TO {username};

-- log_build_success(package, version, build_by, ...)
-- log_build_failure(package, version, build_by, ...)
-------------------------------------------------------------------------------
-- Adds a new entry to the builds table, and any associated files
-------------------------------------------------------------------------------

CREATE FUNCTION log_build_success(
    package TEXT,
    version TEXT,
    built_by INTEGER,
    duration INTERVAL,
    abi_tag TEXT,
    build_files files ARRAY,
    build_deps dependencies ARRAY
)
    RETURNS INTEGER
    LANGUAGE plpgsql
    CALLED ON NULL INPUT
    SECURITY DEFINER
    SET search_path = public, pg_temp
AS $sql$
DECLARE
    new_build_id INTEGER;
BEGIN
    IF ARRAY_LENGTH(build_files, 1) = 0 THEN
        RAISE EXCEPTION integrity_constraint_violation
            USING MESSAGE = 'Successful build must include at least one file';
    END IF;
    INSERT INTO builds (
            package,
            version,
            built_by,
            duration,
            status,
            abi_tag
        )
        VALUES (
            package,
            version,
            built_by,
            duration,
            TRUE,
            abi_tag
        )
        RETURNING build_id
        INTO new_build_id;
    -- We delete the existing entries from files rather than using INSERT..ON
    -- CONFLICT UPDATE because we need to delete dependencies associated with
    -- those files too. This is considerably simpler than a multi-layered
    -- upsert across tables.
    DELETE FROM files f
        USING UNNEST(build_files) AS b
        WHERE f.filename = b.filename;
    INSERT INTO files (
        filename,
        build_id,
        filesize,
        filehash,
        package_tag,
        package_version_tag,
        py_version_tag,
        abi_tag,
        platform_tag,
        requires_python,
        location
    )
        SELECT
            b.filename,
            new_build_id,
            b.filesize,
            b.filehash,
            b.package_tag,
            b.package_version_tag,
            b.py_version_tag,
            b.abi_tag,
            b.platform_tag,
            b.requires_python,
            b.location
        FROM
            UNNEST(build_files) AS b;
    INSERT INTO dependencies (
        filename,
        tool,
        dependency
    )
        SELECT
            d.filename,
            d.tool,
            d.dependency
        FROM
            UNNEST(build_deps) AS d;
    RETURN new_build_id;
END;
$sql$;

CREATE FUNCTION log_build_failure(
    package TEXT,
    version TEXT,
    built_by INTEGER,
    duration INTERVAL,
    abi_tag TEXT
)
    RETURNS INTEGER
    LANGUAGE plpgsql
    CALLED ON NULL INPUT
    SECURITY DEFINER
    SET search_path = public, pg_temp
AS $sql$
DECLARE
    new_build_id INTEGER;
BEGIN
    INSERT INTO builds (
            package,
            version,
            built_by,
            duration,
            status,
            abi_tag
        )
        VALUES (
            package,
            version,
            built_by,
            duration,
            FALSE,
            abi_tag
        )
        RETURNING build_id
        INTO new_build_id;
    RETURN new_build_id;
END;
$sql$;

REVOKE ALL ON FUNCTION log_build_success(
    TEXT, TEXT, INTEGER, INTERVAL, TEXT, files ARRAY, dependencies ARRAY
    ) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION log_build_success(
    TEXT, TEXT, INTEGER, INTERVAL, TEXT, files ARRAY, dependencies ARRAY
    ) TO {username};
REVOKE ALL ON FUNCTION log_build_failure(
    TEXT, TEXT, INTEGER, INTERVAL, TEXT
    ) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION log_build_failure(
    TEXT, TEXT, INTEGER, INTERVAL, TEXT
    ) TO {username};

-- delete_build(package, version)
-------------------------------------------------------------------------------
-- Deletes build, output, and files information for the specified *version*
-- of *package*.
-------------------------------------------------------------------------------

CREATE FUNCTION delete_build(pkg TEXT, ver TEXT)
    RETURNS VOID
    LANGUAGE SQL
    CALLED ON NULL INPUT
    SECURITY DEFINER
    SET search_path = public, pg_temp
AS $sql$
    -- Foreign keys take care of the rest
    DELETE FROM builds b WHERE b.package = pkg AND b.version = ver;
$sql$;

REVOKE ALL ON FUNCTION delete_build(TEXT, TEXT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION delete_build(TEXT, TEXT) TO {username};

-- mark_file_deleted(filename)
-------------------------------------------------------------------------------
-- Marks the specified row in "files" as deleted, by setting "deleted_at" to
-- the current time. This does not remove the row (or any of its
-- "dependencies" rows); it is used when the underlying file has been removed
-- from disk (e.g. as part of a disk-space clean up of old, never-downloaded
-- files) but the build/file metadata should be retained, and the version
-- should not be re-queued for building on the strength of this file's
-- absence alone.
-------------------------------------------------------------------------------

CREATE FUNCTION mark_file_deleted(fn TEXT)
    RETURNS VOID
    LANGUAGE SQL
    CALLED ON NULL INPUT
    SECURITY DEFINER
    SET search_path = public, pg_temp
AS $sql$
    UPDATE files
    SET deleted_at = CURRENT_TIMESTAMP AT TIME ZONE 'UTC'
    WHERE filename = fn
    AND deleted_at IS NULL;
$sql$;

REVOKE ALL ON FUNCTION mark_file_deleted(TEXT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION mark_file_deleted(TEXT) TO {username};

-- mark_version_files_deleted(package, version)
-------------------------------------------------------------------------------
-- Marks every file belonging to the specified *version* of *package* as
-- deleted (see "mark_file_deleted" above), in one call.
-------------------------------------------------------------------------------

CREATE FUNCTION mark_version_files_deleted(pkg TEXT, ver TEXT)
    RETURNS VOID
    LANGUAGE SQL
    CALLED ON NULL INPUT
    SECURITY DEFINER
    SET search_path = public, pg_temp
AS $sql$
    UPDATE files f
    SET deleted_at = CURRENT_TIMESTAMP AT TIME ZONE 'UTC'
    FROM builds b
    WHERE b.build_id = f.build_id
    AND b.package = pkg
    AND b.version = ver
    AND f.deleted_at IS NULL;
$sql$;

REVOKE ALL ON FUNCTION mark_version_files_deleted(TEXT, TEXT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION mark_version_files_deleted(TEXT, TEXT) TO {username};

-- mark_package_files_deleted(package)
-------------------------------------------------------------------------------
-- Marks every file belonging to every version of the specified *package* as
-- deleted (see "mark_file_deleted" above), in one call.
-------------------------------------------------------------------------------

CREATE FUNCTION mark_package_files_deleted(pkg TEXT)
    RETURNS VOID
    LANGUAGE SQL
    CALLED ON NULL INPUT
    SECURITY DEFINER
    SET search_path = public, pg_temp
AS $sql$
    UPDATE files f
    SET deleted_at = CURRENT_TIMESTAMP AT TIME ZONE 'UTC'
    FROM builds b
    WHERE b.build_id = f.build_id
    AND b.package = pkg
    AND f.deleted_at IS NULL;
$sql$;

REVOKE ALL ON FUNCTION mark_package_files_deleted(TEXT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION mark_package_files_deleted(TEXT) TO {username};

-- get_archive_candidates(source_location, max_downloads)
-------------------------------------------------------------------------------
-- Returns the (package, filename) of every file currently at
-- *source_location* whose build received fewer than *max_downloads*
-- downloads in the last month; these are candidates for moving to the
-- archive. Only builds over a month old are considered, so that new files
-- have had a month to gather downloads before they're judged on them.
-------------------------------------------------------------------------------

CREATE FUNCTION get_archive_candidates(source_location VARCHAR(100), max_downloads INTEGER)
    RETURNS TABLE(package TEXT, filename TEXT)
    LANGUAGE SQL
    RETURNS NULL ON NULL INPUT
    SECURITY DEFINER
    SET search_path = public, pg_temp
AS $sql$
    WITH downloads_per_build AS (
        SELECT
            b.build_id,
            COUNT(d.accessed_at) AS download_count
        FROM builds b
        JOIN files f USING (build_id)
        LEFT JOIN downloads d
            ON d.filename = f.filename
            AND d.accessed_at > CURRENT_TIMESTAMP AT TIME ZONE 'UTC' - INTERVAL '1 month'
        WHERE f.location = source_location
        AND f.deleted_at IS NULL
        AND b.built_at < CURRENT_TIMESTAMP AT TIME ZONE 'UTC' - INTERVAL '1 month'
        GROUP BY b.build_id
    )
    SELECT b.package, f.filename
    FROM files f
    JOIN builds b USING (build_id)
    JOIN downloads_per_build dpb USING (build_id)
    WHERE dpb.download_count < max_downloads
    AND f.location = source_location
    AND f.deleted_at IS NULL
    ORDER BY b.package, f.filename;
$sql$;

REVOKE ALL ON FUNCTION get_archive_candidates(VARCHAR, INTEGER) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION get_archive_candidates(VARCHAR, INTEGER) TO {username};

-- get_unarchive_candidates(source_location, min_downloads)
-------------------------------------------------------------------------------
-- Returns the (package, filename) of every file currently at
-- *source_location* whose build received more than *min_downloads*
-- downloads in the last month; these are candidates for moving back from
-- the archive.
-------------------------------------------------------------------------------

CREATE FUNCTION get_unarchive_candidates(source_location VARCHAR(100), min_downloads INTEGER)
    RETURNS TABLE(package TEXT, filename TEXT)
    LANGUAGE SQL
    RETURNS NULL ON NULL INPUT
    SECURITY DEFINER
    SET search_path = public, pg_temp
AS $sql$
    WITH downloads_per_build AS (
        SELECT
            b.build_id,
            COUNT(d.accessed_at) AS download_count
        FROM builds b
        JOIN files f USING (build_id)
        LEFT JOIN downloads d
            ON d.filename = f.filename
            AND d.accessed_at > CURRENT_TIMESTAMP AT TIME ZONE 'UTC' - INTERVAL '1 month'
        WHERE f.location = source_location
        AND f.deleted_at IS NULL
        GROUP BY b.build_id
    )
    SELECT b.package, f.filename
    FROM files f
    JOIN builds b USING (build_id)
    JOIN downloads_per_build dpb USING (build_id)
    WHERE dpb.download_count > min_downloads
    AND f.location = source_location
    AND f.deleted_at IS NULL
    ORDER BY b.package, f.filename;
$sql$;

REVOKE ALL ON FUNCTION get_unarchive_candidates(VARCHAR, INTEGER) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION get_unarchive_candidates(VARCHAR, INTEGER) TO {username};

-- set_files_location(filenames, new_location)
-------------------------------------------------------------------------------
-- Updates the "location" of every file named in *filenames* to
-- *new_location*; used once files have been physically copied between the
-- master and the archive server.
-------------------------------------------------------------------------------

CREATE FUNCTION set_files_location(filenames TEXT[], new_location VARCHAR(100))
    RETURNS VOID
    LANGUAGE SQL
    CALLED ON NULL INPUT
    SECURITY DEFINER
    SET search_path = public, pg_temp
AS $sql$
    UPDATE files
    SET location = new_location
    WHERE filename = ANY(filenames)
    AND deleted_at IS NULL;
$sql$;

REVOKE ALL ON FUNCTION set_files_location(TEXT[], VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION set_files_location(TEXT[], VARCHAR) TO {username};

-- test_package(package)
-------------------------------------------------------------------------------
-- Tests *package* exists as a row in the *packages* table, regardless of
-- whether it is skipped or not.
-------------------------------------------------------------------------------

CREATE FUNCTION test_package(pkg TEXT)
    RETURNS BOOLEAN
    LANGUAGE SQL
    RETURNS NULL ON NULL INPUT
    SECURITY DEFINER
    SET search_path = public, pg_temp
AS $sql$
    SELECT COUNT(*) = 1 FROM packages p WHERE p.package = pkg;
$sql$;

REVOKE ALL ON FUNCTION test_package(TEXT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION test_package(TEXT) TO {username};

-- package_marked_deleted(package)
-------------------------------------------------------------------------------
-- Checks whether *package* has been marked for deletion.
-------------------------------------------------------------------------------

CREATE FUNCTION package_marked_deleted(pkg TEXT)
    RETURNS BOOLEAN
    LANGUAGE SQL
    RETURNS NULL ON NULL INPUT
    SECURITY DEFINER
    SET search_path = public, pg_temp
AS $sql$
    SELECT COUNT(*) = 1
    FROM packages
    WHERE package = pkg
    AND skip = 'deleted';
$sql$;

REVOKE ALL ON FUNCTION package_marked_deleted(TEXT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION package_marked_deleted(TEXT) TO {username};

-- test_package_version(package, version)
-------------------------------------------------------------------------------
-- Tests *version* of *package* exists as a row in the *versions* table,
-- regardless of whether it is skipped or not.
-------------------------------------------------------------------------------

CREATE FUNCTION test_package_version(pkg TEXT, ver TEXT)
    RETURNS BOOLEAN
    LANGUAGE SQL
    RETURNS NULL ON NULL INPUT
    SECURITY DEFINER
    SET search_path = public, pg_temp
AS $sql$
    SELECT COUNT(*) = 1 FROM versions v
    WHERE v.package = pkg AND v.version = ver;
$sql$;

REVOKE ALL ON FUNCTION test_package_version(TEXT, TEXT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION test_package_version(TEXT, TEXT) TO {username};

-- get_versions_deleted(package)
-------------------------------------------------------------------------------
-- Returns any versions of *package* which have been marked for deletion.
-------------------------------------------------------------------------------

CREATE FUNCTION get_versions_deleted(pkg TEXT)
    RETURNS TABLE(
        version versions.version%TYPE
    )
    LANGUAGE SQL
    RETURNS NULL ON NULL INPUT
    SECURITY DEFINER
    SET search_path = public, pg_temp
AS $sql$
    SELECT version
    FROM versions
    WHERE package = pkg
    AND skip = 'deleted';
$sql$;

REVOKE ALL ON FUNCTION get_versions_deleted(TEXT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION get_versions_deleted(TEXT) TO {username};

-- get_build_queue(lim, new_project_delay, new_release_delay)
-------------------------------------------------------------------------------
-- Returns the build-queue, with the specified *lim* of versions per ABI,
-- ordered by ABI, then position in the queue. Packages whose earliest version
-- was released less than *new_project_delay* ago are held back, as are versions
-- released (or given a source distribution, if they were binary only) less than
-- *new_release_delay* ago, to give PyPI time to quarantine malicious projects
-- and releases before we run their code.
-------------------------------------------------------------------------------

CREATE FUNCTION get_build_queue(
    lim INTEGER,
    new_project_delay INTERVAL,
    new_release_delay INTERVAL
)
    RETURNS TABLE(
        abi_tag builds_pending.abi_tag%TYPE,
        package builds_pending.package%TYPE,
        version builds_pending.version%TYPE
    )
    LANGUAGE SQL
    RETURNS NULL ON NULL INPUT
    SECURITY DEFINER
    SET search_path = public, pg_temp
AS $sql$
    SELECT q.abi_tag, q.package, q.version
    FROM
        builds_pending AS q
        JOIN versions AS r
            ON r.package = q.package
            AND r.version = q.version
    WHERE q.position <= lim
    -- GREATEST ignores NULLs
    AND GREATEST(r.released, r.source_added) <=
        CURRENT_TIMESTAMP AT TIME ZONE 'UTC' - new_release_delay
    AND EXISTS (
        SELECT 1
        FROM versions AS v
        WHERE v.package = q.package
        AND v.released <=
            CURRENT_TIMESTAMP AT TIME ZONE 'UTC' - new_project_delay
    )
    ORDER BY q.abi_tag, q.position;
$sql$;

REVOKE ALL ON FUNCTION get_build_queue(INTEGER, INTERVAL, INTERVAL) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION get_build_queue(INTEGER, INTERVAL, INTERVAL) TO {username};

-- get_initial_statistics()
-------------------------------------------------------------------------------
-- Returns a set of statistics used to initialize the big brother process.
-- The all-time download count is the sum of the stored totals in
-- downloads_by_month for complete months, plus a count of the (indexed)
-- downloads since. Any complete months not yet stored are counted and stored
-- first; normally that's at most one month, but the first call on an empty
-- downloads_by_month counts the entire downloads table.
-------------------------------------------------------------------------------

CREATE FUNCTION get_initial_statistics()
    RETURNS TABLE(
        downloads_all          BIGINT
    )
    LANGUAGE plpgsql
    RETURNS NULL ON NULL INPUT
    SECURITY DEFINER
    SET search_path = public, pg_temp
AS $sql$
DECLARE
    -- A month is only treated as complete (and its total stored) once it's
    -- been over for a day, to allow for log entries that arrive late
    complete_before TIMESTAMP := date_trunc('month',
        CURRENT_TIMESTAMP AT TIME ZONE 'UTC' - INTERVAL '1 day');
    stored_until TIMESTAMP;
BEGIN
    SELECT MAX(dbm.month) + INTERVAL '1 month'
    INTO stored_until
    FROM downloads_by_month dbm;
    IF stored_until IS NULL THEN
        SELECT date_trunc('month', MIN(d.accessed_at))
        INTO stored_until
        FROM downloads d;
    END IF;
    IF stored_until < complete_before THEN
        INSERT INTO downloads_by_month (month, total)
        SELECT date_trunc('month', d.accessed_at)::DATE, COUNT(*)
        FROM downloads d
        WHERE d.accessed_at >= stored_until
        AND d.accessed_at < complete_before
        GROUP BY 1
        ON CONFLICT (month) DO NOTHING;
    END IF;
    RETURN QUERY
    SELECT (
        SELECT COALESCE(SUM(dbm.total), 0)
        FROM downloads_by_month dbm
        WHERE dbm.month < complete_before
    )::BIGINT + (
        SELECT COUNT(*)
        FROM downloads d
        WHERE d.accessed_at >= complete_before
    );
END;
$sql$;

REVOKE ALL ON FUNCTION get_initial_statistics() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION get_initial_statistics() TO {username};

-- get_statistics()
-------------------------------------------------------------------------------
-- Returns a single row containing a variety of statistics about the system.
-- This query is designed to be run periodically and should have a relatively
-- bounded runtime (must not exceed 1 minute)
-------------------------------------------------------------------------------

CREATE FUNCTION get_statistics()
    RETURNS TABLE(
        builds_time            INTERVAL,
        builds_size            BIGINT,
        packages_built         INTEGER,
        files_count            INTEGER,
        new_last_hour          INTEGER,
        downloads_last_month   INTEGER,
        downloads_last_hour    INTEGER
    )
    LANGUAGE SQL
    RETURNS NULL ON NULL INPUT
    SECURITY DEFINER
    SET search_path = public, pg_temp
AS $sql$
    WITH build_stats AS (
        SELECT
            COALESCE(SUM(CASE
                -- This guards against including insanely huge durations as
                -- happens when a builder starts without NTP time sync and
                -- records a start time of 1970-01-01 and a completion time
                -- sometime this millennium...
                WHEN duration < INTERVAL '1 week' THEN duration
                ELSE INTERVAL '0'
            END), INTERVAL '0') AS builds_time
        FROM
            builds
    ),
    file_count AS (
        SELECT
            COUNT(*) AS files_count,
            COUNT(DISTINCT package_tag) AS packages_built
        FROM files
        WHERE deleted_at IS NULL
    ),
    file_stats AS (
        -- Exclude armv6l packages as they're just hard-links to armv7l
        -- packages and thus don't really count towards space used ... in most
        -- cases anyway. Also exclude deleted files, as they no longer occupy
        -- any space.
        SELECT COALESCE(SUM(filesize), 0) AS builds_size
        FROM files
        WHERE platform_tag <> 'linux_armv6l'
        AND deleted_at IS NULL
    ),
    download_stats AS (
        SELECT
            COUNT(*) AS downloads_last_month,
            COUNT(*) FILTER (
                WHERE accessed_at > CURRENT_TIMESTAMP AT TIME ZONE 'UTC' - INTERVAL '1 hour'
            ) AS downloads_last_hour
        FROM downloads
        WHERE accessed_at > CURRENT_TIMESTAMP AT TIME ZONE 'UTC' - INTERVAL '30 days'
    ),
    version_stats AS (
        SELECT COUNT(*) AS new_last_hour
        FROM versions
        WHERE released > CURRENT_TIMESTAMP AT TIME ZONE 'UTC' - INTERVAL '1 hour'
    )
    SELECT
        bs.builds_time,
        fs.builds_size,
        CAST(fc.packages_built AS INTEGER),
        CAST(fc.files_count AS INTEGER),
        CAST(vs.new_last_hour AS INTEGER),
        CAST(dl.downloads_last_month AS INTEGER),
        CAST(dl.downloads_last_hour AS INTEGER)
    FROM
        build_stats bs,
        file_count fc,
        file_stats fs,
        version_stats vs,
        download_stats dl;
$sql$;

REVOKE ALL ON FUNCTION get_statistics() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION get_statistics() TO {username};

-- get_builds_last_hour()
-------------------------------------------------------------------------------
-- Returns an ABI separated count of the builds in the last hour
-------------------------------------------------------------------------------

CREATE FUNCTION get_builds_last_hour()
    RETURNS TABLE(
        abi_tag build_abis.abi_tag%TYPE,
        builds  INTEGER
    )
    LANGUAGE SQL
    RETURNS NULL ON NULL INPUT
    SECURITY DEFINER
    SET search_path = public, pg_temp
AS $sql$
    WITH t AS (
        SELECT abi_tag
        FROM builds
        WHERE built_at > CURRENT_TIMESTAMP AT TIME ZONE 'UTC' - INTERVAL '1 hour'
    )
    SELECT b.abi_tag, CAST(COUNT(t.abi_tag) AS INTEGER) AS builds
    FROM build_abis b LEFT JOIN t USING (abi_tag)
    WHERE b.skip = ''
    GROUP BY b.abi_tag;
$sql$;

REVOKE ALL ON FUNCTION get_builds_last_hour() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION get_builds_last_hour() TO {username};

-- get_search_index()
-------------------------------------------------------------------------------
-- Returns a mapping of package name to download counts for all time, and the
-- last 30 days. This is used by the master to construct the search index.
-------------------------------------------------------------------------------

CREATE FUNCTION get_search_index()
    RETURNS TABLE(
        package packages.package%TYPE,
        downloads_recent INTEGER,
        downloads_all INTEGER
    )
    LANGUAGE SQL
    RETURNS NULL ON NULL INPUT
    SECURITY DEFINER
    SET search_path = public, pg_temp
AS $sql$
    SELECT
        p.package,
        CAST(COALESCE(COUNT(d.filename) FILTER (
            WHERE d.accessed_at > CURRENT_TIMESTAMP AT TIME ZONE 'UTC' - INTERVAL '30 days'
        ), 0) AS INTEGER) AS downloads_recent,
        CAST(COALESCE(COUNT(d.filename), 0) AS INTEGER) AS downloads_all
    FROM
        packages AS p
        LEFT JOIN (
            builds AS b
            JOIN files AS f ON b.build_id = f.build_id
            JOIN downloads AS d ON d.filename = f.filename
        ) ON p.package = b.package
    GROUP BY p.package;
$sql$;

REVOKE ALL ON FUNCTION get_search_index() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION get_search_index() TO {username};

-- get_package_files(package)
-------------------------------------------------------------------------------
-- Returns the filenames and hashes of all files built for *package*.
-------------------------------------------------------------------------------

CREATE FUNCTION get_package_files(pkg TEXT)
    RETURNS TABLE(
        filename files.filename%TYPE,
        filehash files.filehash%TYPE
    )
    LANGUAGE SQL
    RETURNS NULL ON NULL INPUT
    SECURITY DEFINER
    SET search_path = public, pg_temp
AS $sql$
    SELECT f.filename, f.filehash
    FROM builds b JOIN files f USING (build_id)
    WHERE b.status AND b.package = pkg;
$sql$;

REVOKE ALL ON FUNCTION get_package_files(TEXT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION get_package_files(TEXT) TO {username};

-- get_version_files(package, version)
-------------------------------------------------------------------------------
-- Returns the filenames of all files for *version* of *package*.
-------------------------------------------------------------------------------

CREATE FUNCTION get_version_files(pkg TEXT, ver TEXT)
    RETURNS TABLE(
        filename files.filename%TYPE
    )
    LANGUAGE SQL
    RETURNS NULL ON NULL INPUT
    SECURITY DEFINER
    SET search_path = public, pg_temp
AS $sql$
    SELECT f.filename
    FROM builds b JOIN files f USING (build_id)
    WHERE b.status AND b.package = pkg AND b.version = ver;
$sql$;

REVOKE ALL ON FUNCTION get_version_files(TEXT, TEXT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION get_version_files(TEXT, TEXT) TO {username};

-- save_rewrites_pending(...)
-------------------------------------------------------------------------------
-- Saves the state of the_secretary task's internal buffer in the
-- rewrites_pending table.
-------------------------------------------------------------------------------

CREATE FUNCTION save_rewrites_pending(data rewrites_pending ARRAY)
    RETURNS VOID
    LANGUAGE SQL
    CALLED ON NULL INPUT
    SECURITY DEFINER
    SET search_path = public, pg_temp
AS $sql$
    DELETE FROM rewrites_pending;
    INSERT INTO rewrites_pending (
        package,
        added_at,
        command
    )
        SELECT
            d.package,
            d.added_at,
            d.command
        FROM
            UNNEST(data) AS d;
$sql$;

REVOKE ALL ON FUNCTION save_rewrites_pending(rewrites_pending ARRAY) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION save_rewrites_pending(rewrites_pending ARRAY) TO {username};

-- load_rewrites_pending()
-------------------------------------------------------------------------------
-- Loads the state of the_secretary's internal buffer from the rewrites_pending
-- table.
-------------------------------------------------------------------------------

CREATE FUNCTION load_rewrites_pending()
    RETURNS TABLE(
        package rewrites_pending.package%TYPE,
        added_at rewrites_pending.added_at%TYPE,
        command rewrites_pending.command%TYPE
    )
    LANGUAGE SQL
    CALLED ON NULL INPUT
    SECURITY DEFINER
    SET search_path = public, pg_temp
AS $sql$
    SELECT package, added_at, command
    FROM rewrites_pending
    ORDER BY added_at;
$sql$;

REVOKE ALL ON FUNCTION load_rewrites_pending() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION load_rewrites_pending() TO {username};

-- delete_rewrites_pending(packages)
-------------------------------------------------------------------------------
-- Removes the specified packages from the rewrites_pending table, once
-- the_secretary has had their pages written (or dropped them), so that a
-- master which stops without saving its buffer doesn't rewrite them again
-- when it next starts.
-------------------------------------------------------------------------------

CREATE FUNCTION delete_rewrites_pending(pkgs TEXT ARRAY)
    RETURNS VOID
    LANGUAGE SQL
    CALLED ON NULL INPUT
    SECURITY DEFINER
    SET search_path = public, pg_temp
AS $sql$
    DELETE FROM rewrites_pending
    WHERE package = ANY(pkgs);
$sql$;

REVOKE ALL ON FUNCTION delete_rewrites_pending(TEXT ARRAY) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION delete_rewrites_pending(TEXT ARRAY) TO {username};

COMMIT;
