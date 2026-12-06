UPDATE configuration SET version = '0.32';

-- get_archive_candidates(source_location, max_downloads)
-------------------------------------------------------------------------------
-- Returns the (package, filename) of every file currently at
-- *source_location* whose build received fewer than *max_downloads*
-- downloads in the last month; these are candidates for moving to the
-- archive. Only builds over a month old are considered, so that new files
-- have had a month to gather downloads before they're judged on them.
-------------------------------------------------------------------------------

CREATE OR REPLACE FUNCTION get_archive_candidates(source_location VARCHAR(100), max_downloads INTEGER)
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
