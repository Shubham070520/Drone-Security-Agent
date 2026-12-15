-- Migration 003: drone-safety alerts are kept per drone (EC-IN-16).
ALTER TABLE alerts ADD COLUMN drone_id TEXT;
