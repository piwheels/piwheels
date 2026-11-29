UPDATE configuration SET version = '0.29';

CREATE TABLE downloads_by_month (
    month   DATE NOT NULL,
    total   BIGINT NOT NULL,

    CONSTRAINT downloads_by_month_pk PRIMARY KEY (month)
);

GRANT SELECT ON downloads_by_month TO {username};

DROP FUNCTION get_initial_statistics();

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

-- Populate downloads_by_month with every complete month so far. This counts
-- the entire downloads table once, so expect it to take a while
SELECT * FROM get_initial_statistics();
