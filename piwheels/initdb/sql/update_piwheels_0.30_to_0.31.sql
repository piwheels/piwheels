UPDATE configuration SET version = '0.31';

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
