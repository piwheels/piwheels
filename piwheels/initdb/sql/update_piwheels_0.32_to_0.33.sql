UPDATE configuration SET version = '0.33';

ALTER TABLE versions ADD COLUMN source_added TIMESTAMP DEFAULT NULL;

-- skip_package_version(package, version, reason)
-------------------------------------------------------------------------------
-- Sets the "skip" field on the specified row in "versions" to the given value.
-- If this enables a "binary only" version, "source_added" is set too, so that
-- get_build_queue can delay building it.
-------------------------------------------------------------------------------

CREATE OR REPLACE FUNCTION skip_package_version(pkg TEXT, ver TEXT, reason TEXT)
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

DROP FUNCTION get_build_queue(INTEGER);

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
