-- Separate databases for the Iceberg catalogue, the operational store and a CDC source system.
CREATE DATABASE catalog;
CREATE DATABASE ops;
CREATE DATABASE shop;
\c shop
CREATE TABLE IF NOT EXISTS customers (
    customer_id TEXT PRIMARY KEY,
    segment TEXT NOT NULL,
    country TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- Full before-images in change events, so updates and deletes carry every column.
ALTER TABLE customers REPLICA IDENTITY FULL;
