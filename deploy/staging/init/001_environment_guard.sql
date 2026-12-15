CREATE SCHEMA IF NOT EXISTS staging_control;
CREATE TABLE IF NOT EXISTS staging_control.environment_guard (
    singleton boolean PRIMARY KEY DEFAULT TRUE CHECK (singleton),
    environment text NOT NULL CHECK (environment = 'staging'),
    marker text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
INSERT INTO staging_control.environment_guard (singleton, environment, marker)
VALUES (TRUE, 'staging', 'RRFF_ANALYTICS_STAGING_V1')
ON CONFLICT (singleton) DO UPDATE
SET environment = EXCLUDED.environment, marker = EXCLUDED.marker;
