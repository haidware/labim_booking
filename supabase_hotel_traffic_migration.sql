CREATE TABLE IF NOT EXISTS public.listing_view_events (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    listing_type text NOT NULL CHECK (listing_type IN ('hotel', 'apartment')),
    listing_id text NOT NULL,
    visitor_hash text NOT NULL CHECK (visitor_hash ~ '^[a-f0-9]{64}$'),
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS listing_view_events_listing_created_idx
    ON public.listing_view_events (listing_type, listing_id, created_at DESC);
CREATE INDEX IF NOT EXISTS listing_view_events_listing_visitor_created_idx
    ON public.listing_view_events (
        listing_type, listing_id, visitor_hash, created_at DESC
    );

ALTER TABLE public.listing_view_events ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE public.listing_view_events FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT ON TABLE public.listing_view_events TO service_role;
REVOKE ALL ON SEQUENCE public.listing_view_events_id_seq
    FROM PUBLIC, anon, authenticated;
GRANT USAGE, SELECT ON SEQUENCE public.listing_view_events_id_seq TO service_role;

CREATE OR REPLACE FUNCTION public.get_command_center_listing_traffic(
    p_today_start timestamptz,
    p_seven_day_start timestamptz,
    p_thirty_day_start timestamptz
)
RETURNS TABLE (
    listing_type text,
    listing_id text,
    views_all_time bigint,
    visitors_all_time bigint,
    views_today bigint,
    visitors_today bigint,
    views_7_days bigint,
    visitors_7_days bigint,
    views_30_days bigint,
    visitors_30_days bigint
)
LANGUAGE sql
STABLE
SECURITY INVOKER
SET search_path = public
AS $function$
    SELECT
        events.listing_type,
        events.listing_id,
        COUNT(*) AS views_all_time,
        COUNT(DISTINCT events.visitor_hash) AS visitors_all_time,
        COUNT(*) FILTER (
            WHERE events.created_at >= p_today_start
        ) AS views_today,
        COUNT(DISTINCT events.visitor_hash) FILTER (
            WHERE events.created_at >= p_today_start
        ) AS visitors_today,
        COUNT(*) FILTER (
            WHERE events.created_at >= p_seven_day_start
        ) AS views_7_days,
        COUNT(DISTINCT events.visitor_hash) FILTER (
            WHERE events.created_at >= p_seven_day_start
        ) AS visitors_7_days,
        COUNT(*) FILTER (
            WHERE events.created_at >= p_thirty_day_start
        ) AS views_30_days,
        COUNT(DISTINCT events.visitor_hash) FILTER (
            WHERE events.created_at >= p_thirty_day_start
        ) AS visitors_30_days
    FROM public.listing_view_events AS events
    GROUP BY GROUPING SETS (
        (events.listing_type, events.listing_id),
        (events.listing_type)
    );
$function$;

REVOKE ALL ON FUNCTION public.get_command_center_listing_traffic(
    timestamptz, timestamptz, timestamptz
) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.get_command_center_listing_traffic(
    timestamptz, timestamptz, timestamptz
) TO service_role;
