PRAGMA foreign_keys = ON;


CREATE TABLE IF NOT EXISTS vehicles (
    vehicle_id TEXT PRIMARY KEY,
    make TEXT,
    model TEXT,
    year INTEGER,
    fuel_type TEXT,
    transmission TEXT,
    start_type TEXT
);


CREATE TABLE IF NOT EXISTS capture_sessions (
    capture_id TEXT PRIMARY KEY,
    vehicle_id TEXT NOT NULL,
    capture_type TEXT NOT NULL,
    metadata_capture_type TEXT,
    variant TEXT NOT NULL,
    description TEXT,
    duration_reported_seconds REAL,
    fuel_level_reported TEXT,
    odometer_reported TEXT,
    outside_temperature_c REAL,
    road_conditions TEXT,
    source_file TEXT,

    FOREIGN KEY (vehicle_id)
        REFERENCES vehicles(vehicle_id)
);


CREATE TABLE IF NOT EXISTS recording_interruptions (
    interruption_id TEXT PRIMARY KEY,
    vehicle_id TEXT NOT NULL,
    capture_type TEXT NOT NULL,
    start_timestamp_us INTEGER NOT NULL,
    end_timestamp_us INTEGER NOT NULL,

    CHECK (
        end_timestamp_us >= start_timestamp_us
    ),

    FOREIGN KEY (vehicle_id)
        REFERENCES vehicles(vehicle_id)
);


CREATE TABLE IF NOT EXISTS can_log_files (
    source_id INTEGER PRIMARY KEY,
    capture_id TEXT NOT NULL,
    relative_path TEXT NOT NULL UNIQUE,
    file_sha256 TEXT NOT NULL,

    FOREIGN KEY (capture_id)
        REFERENCES capture_sessions(capture_id)
);


CREATE TABLE IF NOT EXISTS can_frames (
    source_id INTEGER NOT NULL,
    line_number INTEGER NOT NULL,
    timestamp_us INTEGER NOT NULL,
    interface TEXT NOT NULL,
    can_id INTEGER NOT NULL,
    is_extended INTEGER NOT NULL,
    data_length INTEGER NOT NULL,
    payload BLOB NOT NULL,

    PRIMARY KEY (
        source_id,
        line_number
    ),

    CHECK (
        is_extended IN (0, 1)
    ),

    CHECK (
        data_length BETWEEN 0 AND 8
    ),

    CHECK (
        length(payload) = data_length
    ),

    FOREIGN KEY (source_id)
        REFERENCES can_log_files(source_id)
);


CREATE INDEX IF NOT EXISTS idx_can_timestamp
ON can_frames(source_id, timestamp_us);


CREATE INDEX IF NOT EXISTS idx_can_message
ON can_frames(source_id, can_id, timestamp_us);