UPDATE configuration SET version = '0.33';

DROP FUNCTION get_build_queue(INTEGER);

-- get_build_queue(lim, new_project_delay, new_release_delay)
-------------------------------------------------------------------------------
-- Returns the build-queue, with the specified *lim* of versions per ABI,
-- ordered by ABI, then position in the queue. Packages whose earliest version
-- was released less than *new_project_delay* ago are held back, as are versions
-- released less than *new_release_delay* ago, to give PyPI time to quarantine
-- malicious projects and releases before we run their code.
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
    AND r.released <=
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
