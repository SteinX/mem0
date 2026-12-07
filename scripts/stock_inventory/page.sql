WITH page AS MATERIALIZED (
    SELECT id, payload->'superseded_by' AS marker
    FROM public.memories WHERE {predicate} ORDER BY id LIMIT %s
)
SELECT a.id,
    CASE
        WHEN a.marker IS NULL OR a.marker IN ('null', 'false', '0', '""', '[]', '{}')
            THEN 'no_truthy_marker'
        WHEN jsonb_typeof(a.marker) <> 'string' OR target.id IS NULL OR target.id = a.id
            THEN 'unresolved_hold'
        WHEN target.marker IS NOT NULL AND target.marker NOT IN ('null', 'false', '0', '""', '[]', '{}')
            THEN 'chain_hold'
        ELSE 'target_present_unverified'
    END
FROM page a LEFT JOIN LATERAL (
    SELECT id, payload->'superseded_by' AS marker FROM public.memories
    WHERE id = CASE WHEN jsonb_typeof(a.marker) = 'string'
        AND a.marker#>>'{}' ~ '^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$'
        THEN (a.marker#>>'{}')::uuid END
    LIMIT 1
) target ON true ORDER BY a.id
