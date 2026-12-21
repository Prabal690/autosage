-- ==================================================
-- AUTOSAGE RESEARCH DATABASE
-- Schema Version 1
-- ==================================================

CREATE TABLE IF NOT EXISTS datasets (
    dataset_id TEXT PRIMARY KEY,
    description TEXT NOT NULL,
    license_status TEXT NOT NULL
);


CREATE TABLE IF NOT EXISTS source_files (
    source_id INTEGER PRIMARY KEY,
    dataset_id TEXT NOT NULL,
    source_path TEXT NOT NULL,
    file_format TEXT,

    profiled_rows INTEGER,
    overlapping_capture INTEGER NOT NULL DEFAULT 0,

    UNIQUE (dataset_id, source_path),

    FOREIGN KEY (dataset_id)
        REFERENCES datasets(dataset_id)
);


CREATE TABLE IF NOT EXISTS vehicles (
    vehicle_id INTEGER PRIMARY KEY,
    dataset_id TEXT NOT NULL,
    source_vehicle_key TEXT NOT NULL,

    manufacturer TEXT,
    model TEXT,
    model_year INTEGER,
    fuel_type TEXT,
    powertrain_type TEXT,

    UNIQUE (dataset_id, source_vehicle_key),

    FOREIGN KEY (dataset_id)
        REFERENCES datasets(dataset_id)
);


CREATE TABLE IF NOT EXISTS recording_sessions (
    session_id INTEGER PRIMARY KEY,

    dataset_id TEXT NOT NULL,
    vehicle_id INTEGER,

    source_session_key TEXT NOT NULL,
    capture_type TEXT,

    start_timestamp_us INTEGER,
    end_timestamp_us INTEGER,

    UNIQUE (dataset_id, source_session_key),

    FOREIGN KEY (dataset_id)
        REFERENCES datasets(dataset_id),

    FOREIGN KEY (vehicle_id)
        REFERENCES vehicles(vehicle_id)
);


-- ==================================================
-- SIGNAL REGISTRY
-- ==================================================

CREATE TABLE IF NOT EXISTS signal_definitions (
    signal_name TEXT PRIMARY KEY,
    canonical_unit TEXT
);


CREATE TABLE IF NOT EXISTS signal_mappings (
    dataset_id TEXT NOT NULL,
    signal_name TEXT NOT NULL,

    source_column TEXT,

    total_source_rows INTEGER,
    numeric_rows INTEGER,
    coverage_pct REAL,

    source_min REAL,
    source_max REAL,

    conversion_factor REAL,
    mapping_status TEXT NOT NULL,

    PRIMARY KEY (dataset_id, signal_name),

    FOREIGN KEY (dataset_id)
        REFERENCES datasets(dataset_id),

    FOREIGN KEY (signal_name)
        REFERENCES signal_definitions(signal_name)
);


-- ==================================================
-- NORMALIZED VEHICLE TELEMETRY
-- ==================================================

CREATE TABLE IF NOT EXISTS telemetry (

    source_id INTEGER NOT NULL,
    source_row INTEGER NOT NULL,

    session_id INTEGER NOT NULL,

    timestamp_utc_us INTEGER,
    relative_time_ms REAL,
    original_timestamp TEXT,

    engine_rpm REAL,
    vehicle_speed_kmh REAL,

    coolant_temp_c REAL,
    intake_air_temp_c REAL,
    outside_air_temp_c REAL,
    engine_oil_temp_c REAL,

    engine_load_pct REAL,
    absolute_load_pct REAL,

    maf_gps REAL,
    manifold_pressure_kpa REAL,

    fuel_rate_lph REAL,
    fuel_economy_l_per_100km REAL,
    fuel_level_pct REAL,

    throttle_position_pct REAL,

    obd_adapter_voltage_v REAL,

    short_fuel_trim_b1_pct REAL,
    long_fuel_trim_b1_pct REAL,

    short_fuel_trim_b2_pct REAL,
    long_fuel_trim_b2_pct REAL,

    hv_battery_voltage_v REAL,
    hv_battery_current_a REAL,
    hv_battery_soc_pct REAL,

    longitudinal_acceleration_ms2 REAL,
    vertical_acceleration_ms2 REAL,

    engine_vibration_frequency_hz REAL,

    road_surface TEXT,
    traffic_condition TEXT,
    driving_style TEXT,

    PRIMARY KEY (source_id, source_row),

    FOREIGN KEY (source_id)
        REFERENCES source_files(source_id),

    FOREIGN KEY (session_id)
        REFERENCES recording_sessions(session_id)

) WITHOUT ROWID;


-- ==================================================
-- RAW CAN FRAMES
-- ==================================================

CREATE TABLE IF NOT EXISTS can_frames (

    source_id INTEGER NOT NULL,
    source_row INTEGER NOT NULL,

    session_id INTEGER NOT NULL,

    timestamp_epoch_us INTEGER,
    timestamp_monotonic_ns INTEGER,

    interface TEXT,
    can_id INTEGER,

    is_extended INTEGER,
    is_remote INTEGER,
    is_error INTEGER,
    is_fd INTEGER,

    dlc INTEGER,
    payload BLOB,

    PRIMARY KEY (source_id, source_row),

    FOREIGN KEY (source_id)
        REFERENCES source_files(source_id),

    FOREIGN KEY (session_id)
        REFERENCES recording_sessions(session_id)

) WITHOUT ROWID;


-- ==================================================
-- GPS DATA
-- ==================================================

CREATE TABLE IF NOT EXISTS gps_readings (

    source_id INTEGER NOT NULL,
    source_row INTEGER NOT NULL,

    session_id INTEGER NOT NULL,

    timestamp_epoch_us INTEGER,

    latitude_deg REAL,
    longitude_deg REAL,
    altitude_m REAL,

    PRIMARY KEY (source_id, source_row),

    FOREIGN KEY (source_id)
        REFERENCES source_files(source_id),

    FOREIGN KEY (session_id)
        REFERENCES recording_sessions(session_id)

) WITHOUT ROWID;


-- ==================================================
-- VEHICLE EVENTS
-- ==================================================

CREATE TABLE IF NOT EXISTS vehicle_events (

    event_id INTEGER PRIMARY KEY,

    source_id INTEGER NOT NULL,
    source_row INTEGER NOT NULL,
    session_id INTEGER NOT NULL,

    timestamp_epoch_us INTEGER,

    event_type TEXT,
    original_annotation TEXT NOT NULL,

    UNIQUE (source_id, source_row),

    FOREIGN KEY (source_id)
        REFERENCES source_files(source_id),

    FOREIGN KEY (session_id)
        REFERENCES recording_sessions(session_id)
);


CREATE TABLE IF NOT EXISTS recording_interruptions (

    interruption_id INTEGER PRIMARY KEY,

    source_id INTEGER NOT NULL,
    source_row INTEGER NOT NULL,
    session_id INTEGER NOT NULL,

    start_timestamp_us INTEGER,
    end_timestamp_us INTEGER,
    duration_seconds REAL,

    UNIQUE (source_id, source_row),

    FOREIGN KEY (source_id)
        REFERENCES source_files(source_id),

    FOREIGN KEY (session_id)
        REFERENCES recording_sessions(session_id)
);


CREATE TABLE IF NOT EXISTS refueling_events (

    refueling_id INTEGER PRIMARY KEY,

    source_id INTEGER NOT NULL,
    source_row INTEGER NOT NULL,
    session_id INTEGER,

    timestamp_epoch_us INTEGER,
    fuel_quantity_liters REAL,
    original_record_json TEXT,

    UNIQUE (source_id, source_row),

    FOREIGN KEY (source_id)
        REFERENCES source_files(source_id),

    FOREIGN KEY (session_id)
        REFERENCES recording_sessions(session_id)
);


-- ==================================================
-- QUALITY TRACKING
-- ==================================================

CREATE TABLE IF NOT EXISTS data_quality_issues (

    issue_id INTEGER PRIMARY KEY,

    source_id INTEGER NOT NULL,
    source_row INTEGER,

    signal_name TEXT,
    issue_type TEXT NOT NULL,

    original_value TEXT,
    description TEXT,

    FOREIGN KEY (source_id)
        REFERENCES source_files(source_id)
);


-- ==================================================
-- INDEXES
-- ==================================================

CREATE INDEX IF NOT EXISTS idx_telemetry_session_time
ON telemetry (session_id, timestamp_utc_us);


CREATE INDEX IF NOT EXISTS idx_telemetry_session_relative
ON telemetry (session_id, relative_time_ms);


CREATE INDEX IF NOT EXISTS idx_can_session_id_time
ON can_frames (session_id, can_id, timestamp_epoch_us);


CREATE INDEX IF NOT EXISTS idx_events_session_time
ON vehicle_events (session_id, timestamp_epoch_us);

-- ==================================================
-- RECORDING SOURCE RELATIONSHIPS
-- ==================================================

CREATE TABLE IF NOT EXISTS session_sources (

    session_id INTEGER NOT NULL,
    source_id INTEGER NOT NULL,

    source_role TEXT NOT NULL,

    PRIMARY KEY (session_id, source_id),

    FOREIGN KEY (session_id)
        REFERENCES recording_sessions(session_id),

    FOREIGN KEY (source_id)
        REFERENCES source_files(source_id)
);


-- ==================================================
-- ORIGINAL VEHICLE METADATA
-- ==================================================

CREATE TABLE IF NOT EXISTS vehicle_metadata (

    vehicle_id INTEGER NOT NULL,
    source_id INTEGER NOT NULL,

    sheet_name TEXT NOT NULL,
    source_row INTEGER NOT NULL,

    metadata_json TEXT NOT NULL,

    PRIMARY KEY (
        vehicle_id,
        source_id,
        sheet_name,
        source_row
    ),

    FOREIGN KEY (vehicle_id)
        REFERENCES vehicles(vehicle_id),

    FOREIGN KEY (source_id)
        REFERENCES source_files(source_id)
);


-- ==================================================
-- ORIGINAL CAPTURE METADATA
-- ==================================================

CREATE TABLE IF NOT EXISTS session_metadata (

    session_id INTEGER NOT NULL,
    source_id INTEGER NOT NULL,

    metadata_json TEXT NOT NULL,

    PRIMARY KEY (session_id, source_id),

    FOREIGN KEY (session_id)
        REFERENCES recording_sessions(session_id),

    FOREIGN KEY (source_id)
        REFERENCES source_files(source_id)
);